# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The live-view wire types, pinned across the two languages that share them.

Rule 2 says prefer a CI guard over a prose rule, and this is the cleanest case of
it in the repo: `vaf/core/progress.py` names ten wire types in Python and
`web/app/page.tsx` switches on the same ten literals in TypeScript, and NOTHING
else connects them. A rename on one side is not an error on the other - the
frontend's else-if chain has no default branch, so the payload arrives, matches
nothing and is dropped in silence.

THE INCIDENT CLASS THIS GUARDS. Two fields have already been lost exactly this
way, `diffs` and `activity`, and the comment recording it still sits in
page.tsx's coder handler. Both were backend payload changes that the field-by-field
rebuild on the frontend simply did not forward. A type rename is the same failure
one level up: instead of one missing field, the whole view goes dark.

WHAT THIS DELIBERATELY DOES NOT REQUIRE. An embedder's own view type does not have
to appear in `VAF_LIVE_VIEW_TYPES`. That set is VAF's own ten views, and it is
what the guard can check; a third party declares their own type and ships their own
consumer, which this repo cannot see.

THE FIELDS, ONE LEVEL DOWN. For all ten views the page rebuilds field by field
(`coder_state`, `research_state`, `document_state`, `librarian_state`, `browser_state`,
`learn_state`, `browser_frame_update`, `browser_step_update`, `subagent_update`,
`browser_interactive_state`) the field list is declared too, `VAF_LIVE_VIEW_FIELDS`, and the
second half of this file pins every copy of it: the producers' literal payloads (for the
interactive browser, its one builder `lease_state`), the page branch's `data.<field>` reads,
the page's DeclaredView state types, the terminal panels' reads, the bridge model's typed
overlap and the two docs. The objects inside the views (`VAF_LIVE_VIEW_SHAPE_TYPES`) are pinned
one level further down: every object literal of their builders, the window's `ShapeObject`
types, the terminal's section keys and the protocol doc's payload lines. The page
scanner and the generic producer scan live in tests/_page_frames.py, shared with
tests/test_frame_payload_fields.py (the framework's other events and the server's own frames).
"""
import ast
import re
from collections import Counter
from pathlib import Path

import pytest

from _page_frames import (PAGE, PAGE_EXTRAS, PAGE_UNREAD, _own_returns, _parents, _reads_of,
                          _trees, _unreadable_of, frame_producer_values, frame_producers,
                          name_bindings, page_reads, page_unreadable)
from vaf.core.progress import (VAF_LIVE_VIEW_FIELD_TYPES, VAF_LIVE_VIEW_FIELDS,
                               VAF_LIVE_VIEW_SHAPE_TYPES, VAF_LIVE_VIEW_TYPES)

ROOT = Path(__file__).resolve().parents[1]
INTERFACE = ROOT / "vaf" / "harness" / "web_interface.py"


def _produced_types() -> dict:
    """Every live-view type a producer under vaf/ hands the event port, with where: the
    first argument of `StatePublisher(...)` and the type of `publish(None, "...", ...)`.
    A literal at the call, because that is the type the browser switches on."""
    found = {}
    for path, tree in _trees():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            arg = None
            if name == "StatePublisher" and node.args:
                arg = node.args[0]
            elif (name == "publish" and len(node.args) >= 2
                  and isinstance(node.args[0], ast.Constant) and node.args[0].value is None):
                arg = node.args[1]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.setdefault(arg.value, []).append(
                    f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
    return found


def test_every_declared_view_type_has_a_frontend_handler() -> None:
    """A type the backend sends and the frontend does not know is a silent drop."""
    src = PAGE.read_text(encoding="utf-8")
    missing = [t for t in sorted(VAF_LIVE_VIEW_TYPES)
               if f"data.type === '{t}'" not in src]
    assert not missing, (
        f"no handler in web/app/page.tsx for: {missing}. The type dispatch there has no "
        "default branch, so these payloads arrive and are dropped without a trace."
    )


def test_every_declared_view_type_is_actually_produced() -> None:
    """A type nobody sends is a promise the set should not be making.
    MUTATION: rename the browser loop's "browser_step_update" - red."""
    produced = _produced_types()
    unsent = sorted(t for t in VAF_LIVE_VIEW_TYPES if t not in produced)
    assert not unsent, (
        f"declared in VAF_LIVE_VIEW_TYPES but produced nowhere under vaf/: {unsent}. "
        "Either wire it up or drop it from the set."
    )


def test_the_set_is_complete_for_what_the_publishers_produce() -> None:
    """The other direction: a new live view must join the set, or it is unguarded.
    Every StatePublisher's type is a live view by construction.
    MUTATION: add StatePublisher("scanner_state") anywhere under vaf/tools - red."""
    produced = _produced_types()
    publishers = set()
    for path, tree in _trees():
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "StatePublisher"
                    and node.args and isinstance(node.args[0], ast.Constant)):
                publishers.add(node.args[0].value)
    unguarded = sorted(publishers - set(VAF_LIVE_VIEW_TYPES))
    assert not unguarded, (
        f"live view types published but not declared: {unguarded} at "
        f"{[produced[t] for t in unguarded]}. Add them to VAF_LIVE_VIEW_TYPES in "
        "vaf/core/progress.py so this guard covers them."
    )


def test_the_web_listener_maps_exactly_the_declared_set() -> None:
    """The web listener's live views ARE the declared set, imported, not copied: a second
    list would be a second place to forget a view."""
    from vaf.harness import web_interface

    import vaf

    assert web_interface._LIVE_VIEW_FRAMES is VAF_LIVE_VIEW_TYPES
    assert VAF_LIVE_VIEW_TYPES <= vaf.UI_EVENT_TYPES


def test_the_wire_type_is_never_derived_from_a_name() -> None:
    """`subagent_update` is the coder's live editor feed and matches no naming rule.

    Any `f"{kind}_state"` decoration renames it to a type the frontend does not
    handle, and the editor pane goes dark. The map is the identity map on purpose.
    """
    src = INTERFACE.read_text(encoding="utf-8")
    assert '"type": f"' not in src and "'type': f'" not in src, (
        "a wire type is being built with an f-string in web_interface.py; the type must "
        "be a literal, because subagent_update is not derivable from any agent name"
    )
    for path, tree in _trees():
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "StatePublisher"
                    and node.args):
                assert isinstance(node.args[0], ast.Constant), (
                    f"{path.relative_to(ROOT).as_posix()}:{node.lineno} builds a live-view type; "
                    "it must be a literal")


def test_one_relay_for_the_live_views() -> None:
    """The reason this guard exists: eight copies of one transport fork once. One relay
    hop in the web listener, shrink-only: a second copy is a second place for the session
    and room stamps to be right about."""
    src = INTERFACE.read_text(encoding="utf-8")
    assert src.count("relay(payload)") == 1, (
        "the live-view relay is called more than once in web_interface.py; there must be "
        "exactly one, in _deliver_live_view"
    )


# ── the declared payload fields of the live views ───────────────────────────
#
# `VAF_LIVE_VIEW_FIELDS` is the field list of the ten views the page rebuilds key by key.
# Every copy of that list is pinned to it below: the producers (by their literal payload), the
# page's rebuild (by its `data.<field>` reads), the page's state types (DeclaredView, checked
# by the TypeScript build and by tests/test_live_view_fields_web.py), the terminal panels'
# reads and the two docs. The generated TypeScript and the snapshot are
# pinned in tests/test_wire_contract_snapshot.py.

SUBAGENT_WINDOW = ROOT / "web" / "components" / "SubAgentWindow.tsx"
AGENT_PANELS = ROOT / "vaf" / "cli" / "agent_panels.py"
FLOW_DOC = ROOT / "docs" / "web-ui" / "WEBUI_WEBSOCKET_FLOW.md"
EMBEDDING_DOC = ROOT / "docs" / "EMBEDDING.md"

# Literal, so a mutation of the declaration cannot carry the test with it.
_DECLARED = {
    "coder_state": {"activity", "diffs", "fileTree", "git", "guards", "linterOk", "loop",
                    "phases", "projectName", "projectPath", "taskProgress", "tasks"},
    "research_state": {"loop", "sections", "sectionsHtml", "sources", "stage", "topic",
                       "wordsTarget"},
    "document_state": {"docType", "format", "loop", "placeholders", "savePath", "sections",
                       "sectionsHtml", "stage", "title", "wordsTarget"},
    "librarian_state": {"activity", "currentFolder", "drives", "entries", "readOnly", "root",
                        "search", "stage", "topFolders", "totalFiles", "totalFolders",
                        "totalSize"},
    "browser_state": {"actions", "history", "maxSteps", "status", "step", "task", "url",
                      "vision"},
    "learn_state": {"batch", "batchesTotal", "docId", "docName", "docTag", "phase"},
    "browser_frame_update": {"frame", "timestamp", "url"},
    "browser_step_update": {"line"},
    "subagent_update": {"agentName", "code", "file", "model", "presence", "provider", "status",
                        "steps", "taskId"},
    "browser_interactive_state": {"reason", "resumable", "saving", "status", "streamPath",
                                  "viewerConnected"},
}
# The objects inside the views, literal for the same reason: shape -> fields, view -> field ->
# shape reference, and shape -> field -> shape reference.
_VIEW_SHAPES = {
    "research_section": {"status", "targetWords", "title", "words"},
    "research_source": {"domain", "title", "url"},
    "document_section": {"status", "targetWords", "title", "words"},
    "document_placeholder": {"name", "source", "value"},
    "librarian_location": {"items", "name", "sizeBytes", "type"},
    "librarian_top_folder": {"name", "sizeBytes"},
    "librarian_drive": {"connected", "kind", "name", "totalBytes", "usedBytes"},
    "librarian_search": {"hits", "query"},
    "librarian_activity": {"cls", "text"},
    "librarian_folder": {"entries", "fileCount", "folderCount", "name", "path", "totalSize",
                         "types"},
    "librarian_file_type": {"count", "type"},
    "librarian_folder_entry": {"isDir", "match", "modified", "name", "sizeBytes", "type"},
    "coder_file": {"name", "size", "status"},
    "coder_git": {"branch", "commits", "dirty"},
    "coder_commit": {"msg", "sha", "when"},
    "coder_task": {"status", "title"},
    "coder_guard": {"detail", "kind", "label", "loop"},
    "coder_phase": {"name", "status"},
    "browser_action": {"status", "text", "verb"},
    "subagent_step": {"actions", "description", "id", "status", "title"},
}
# The keys every object of a shape carries: all of them, except a drive's `connected`, which only
# the cloud drive has.
_VIEW_ALWAYS = {**_VIEW_SHAPES,
                "librarian_drive": _VIEW_SHAPES["librarian_drive"] - {"connected"}}
_VIEW_NESTED = {
    "coder_state": {"fileTree": "coder_file[]", "git": "coder_git", "guards": "coder_guard[]",
                    "phases": "coder_phase[]", "tasks": "coder_task[]"},
    "research_state": {"sections": "research_section[]", "sources": "research_source[]"},
    "document_state": {"placeholders": "document_placeholder[]",
                       "sections": "document_section[]"},
    "librarian_state": {"activity": "librarian_activity[]", "currentFolder": "librarian_folder",
                        "drives": "librarian_drive[]", "entries": "librarian_location[]",
                        "search": "librarian_search", "topFolders": "librarian_top_folder[]"},
    "browser_state": {"actions": "browser_action[]"},
    "subagent_update": {"steps": "subagent_step[]"},
}
_VIEW_SHAPE_NESTED = {
    "coder_git": {"commits": "coder_commit[]"},
    "librarian_folder": {"entries": "librarian_folder_entry[]",
                         "types": "librarian_file_type[]"},
}
# The state view of each declared type in SubAgentWindow.tsx; learn_state lives in the page.
_WINDOW_TYPES = {"coder_state": "CoderViewState", "research_state": "ResearchViewState",
                 "document_state": "DocumentViewState", "librarian_state": "LibrarianViewState",
                 "browser_state": "BrowserViewState"}


def test_the_declared_fields_are_the_ten_views() -> None:
    """MUTATIONS: add "elapsed" to coder_state, or to subagent_update, in vaf/core/progress.py -
    red; add "ticket" to browser_interactive_state, or drop its "resumable" - red."""
    import types

    import vaf

    from vaf.core import progress

    assert "VAF_LIVE_VIEW_FIELDS" in progress.__all__
    assert isinstance(VAF_LIVE_VIEW_FIELDS, types.MappingProxyType)
    assert {kind: set(fields) for kind, fields in VAF_LIVE_VIEW_FIELDS.items()} == _DECLARED
    assert all(isinstance(fields, frozenset) for fields in VAF_LIVE_VIEW_FIELDS.values())
    assert set(VAF_LIVE_VIEW_FIELDS) <= VAF_LIVE_VIEW_TYPES
    assert set(VAF_LIVE_VIEW_FIELDS) == VAF_LIVE_VIEW_TYPES
    assert sum(len(fields) for fields in VAF_LIVE_VIEW_FIELDS.values()) == 74
    # Named boundary (progress.py docstring): not on the facade.
    assert not hasattr(vaf, "VAF_LIVE_VIEW_FIELDS")
    assert "VAF_LIVE_VIEW_FIELDS" not in vaf.__all__


def test_the_view_shapes_are_declared_beside_the_views() -> None:
    """The framework declares the objects its views hold, field for field and with the one field
    a builder may leave out, and names no shape it does not declare: a reference in a vaf/core
    table that only the harness declares would turn the dependency round. MUTATIONS: drop `when`
    from `coder_commit` in vaf/core/progress.py - red; move `coder_git` into
    `SERVER_OWN_SHAPE_TYPES` (vaf/harness/ws_protocol.py) - red; write `"str?"` for
    `coder_commit.when` - red; write `"room_line[]?"` for it - red, and red as a foreign shape
    too, because the `?` is taken off first."""
    import types

    import vaf

    from vaf.core import progress
    from vaf.core.agent_events import VAF_EVENT_FIELD_TYPES
    from vaf.harness.ws_protocol import VALUE_TYPE_NAMES

    assert "VAF_LIVE_VIEW_SHAPE_TYPES" in progress.__all__
    # Named boundary (progress.py docstring): not on the facade.
    assert not hasattr(vaf, "VAF_LIVE_VIEW_SHAPE_TYPES")
    assert isinstance(VAF_LIVE_VIEW_SHAPE_TYPES, types.MappingProxyType)
    assert all(isinstance(fields, types.MappingProxyType)
               for fields in VAF_LIVE_VIEW_SHAPE_TYPES.values())
    assert {shape: set(fields) for shape, fields in VAF_LIVE_VIEW_SHAPE_TYPES.items()} == (
        _VIEW_SHAPES)
    assert sum(map(len, _VIEW_SHAPES.values())) == 69
    # A value type of names, not of quoted literals or a union, is a reference or a grammar name.
    named = {}
    for table in (VAF_LIVE_VIEW_FIELD_TYPES, VAF_EVENT_FIELD_TYPES, VAF_LIVE_VIEW_SHAPE_TYPES):
        for owner, fields in table.items():
            for field, token in fields.items():
                name = token.removesuffix("?").removesuffix("[]")
                if re.fullmatch(r"[a-z][a-z_0-9]*", name) and name not in VALUE_TYPE_NAMES:
                    named[(owner, field)] = name
    foreign = {where: name for where, name in named.items()
               if name not in VAF_LIVE_VIEW_SHAPE_TYPES}
    assert not foreign, (
        f"a vaf/core table names shapes it does not declare: {foreign}; declare each in "
        "VAF_LIVE_VIEW_SHAPE_TYPES (vaf/core/progress.py), beside the views")
    assert {where: ref.removesuffix("[]") for table in (_VIEW_NESTED, _VIEW_SHAPE_NESTED)
            for owner, inner in table.items()
            for where, ref in (((owner, field), ref) for field, ref in inner.items())} == named
    optional = {(shape, field) for shape, fields in VAF_LIVE_VIEW_SHAPE_TYPES.items()
                for field, token in fields.items() if token.endswith("?")}
    assert optional == {("librarian_drive", "connected")}, (
        f"vaf/core/progress.py marks {sorted(optional)} with `?`; a field takes it exactly when "
        "a builder of the shape leaves it out")


def _tree_of(rel: str) -> ast.Module:
    for path, tree in _trees():
        if path.relative_to(ROOT).as_posix() == rel:
            return tree
    raise AssertionError(f"{rel} is gone")


def _function(tree: ast.Module, name: str, anchor: str) -> ast.AST:
    found = [node for node in ast.walk(tree)
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    assert len(found) == 1, f"anchor lost: {anchor} ({len(found)} functions named {name})"
    return found[0]


def _keys(node: ast.Dict, anchor: str) -> set:
    keys = set()
    for key in node.keys:
        assert isinstance(key, ast.Constant) and isinstance(key.value, str), (
            f"{anchor}: a payload key that is not a literal (or a ** spread) at line "
            f"{node.lineno}; the field list must be readable")
        keys.add(key.value)
    return keys


def _assigned_dict(func: ast.AST, target: str, anchor: str) -> ast.Dict:
    """The one `<target> = {...}` in `func`; `target` is a name or `self.<attr>`."""
    found = []
    for node in ast.walk(func):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            for tgt in node.targets:
                text = ast.unparse(tgt)
                if text == target:
                    found.append(node.value)
    assert len(found) == 1, f"anchor lost: {anchor} ({len(found)} dict assignments to {target})"
    return found[0]


# The methods that change a dict in place. A payload is built by its literal; any of these on
# the anchored variable would add or drop a key the literal does not show.
_MUTATORS = frozenset({"update", "setdefault", "pop", "popitem", "clear", "__setitem__",
                       "__delitem__", "__ior__"})


def _writes(scope: ast.AST, var: str, anchor: str):
    """Every write to `var` (a name or `self.<attr>`) in `scope`: how often it is bound, the
    literal keys stored later (`var["k"] = ...`, `.update({...})`, `.setdefault("k", ...)`),
    and the writes whose key cannot be read (a computed key, a non-literal update, a pop,
    a del, an augmented assignment). Reads are not writes."""
    binds, later, unreadable = 0, set(), []
    for node in ast.walk(scope):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
            if isinstance(node, ast.AugAssign) and ast.unparse(node.target) == var:
                unreadable.append(f"line {node.lineno}: {ast.unparse(node)}")
                continue
        elif isinstance(node, ast.Delete):
            for tgt in node.targets:
                if isinstance(tgt, ast.Subscript) and ast.unparse(tgt.value) == var:
                    unreadable.append(f"line {node.lineno}: {ast.unparse(node)}")
        for tgt in targets:
            for sub in ast.walk(tgt):
                if isinstance(sub, (ast.Name, ast.Attribute)) and ast.unparse(sub) == var \
                        and sub is tgt:
                    binds += 1
                elif (isinstance(sub, ast.Subscript) and ast.unparse(sub.value) == var
                      and isinstance(sub.ctx, ast.Store)):
                    if isinstance(sub.slice, ast.Constant) and isinstance(sub.slice.value, str):
                        later.add(sub.slice.value)
                    else:
                        unreadable.append(f"line {node.lineno}: {ast.unparse(node)}")
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in _MUTATORS and ast.unparse(node.func.value) == var):
            first = node.args[0] if node.args else None
            if node.func.attr == "update" and isinstance(first, ast.Dict) and not node.keywords:
                later |= _keys(first, anchor)
            elif (node.func.attr == "setdefault" and isinstance(first, ast.Constant)
                  and isinstance(first.value, str)):
                later.add(first.value)
            else:
                unreadable.append(f"line {node.lineno}: {ast.unparse(node)}")
    assert not unreadable, f"{anchor}: writes to {var} whose keys cannot be read: {unreadable}"
    return binds, later


def _built_once(scope: ast.AST, var: str, anchor: str) -> None:
    """`var` is bound once and never written again: the literal is the whole payload."""
    binds, later = _writes(scope, var, anchor)
    assert binds == 1, f"{anchor}: {var} is bound {binds} times, expected once"
    assert not later, f"{anchor}: keys written into {var} after it was built: {sorted(later)}"


def _publish_firsts(tree: ast.AST, receiver: str) -> list:
    """The first argument of every `<receiver>.publish(...)` in the module."""
    return [node.args[0] if node.args else None for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "publish" and ast.unparse(node.func.value) == receiver]


def _publisher_of(tree: ast.AST, kind: str, anchor: str) -> str:
    """The one variable `StatePublisher("<kind>", ...)` is bound to in the module: a second
    publisher of the same view would publish what no anchor reads."""
    found = [ast.unparse(node.targets[0]) for node in ast.walk(tree)
             if isinstance(node, ast.Assign) and len(node.targets) == 1
             and isinstance(node.value, ast.Call)
             and ast.unparse(node.value.func).endswith("StatePublisher")
             and node.value.args and isinstance(node.value.args[0], ast.Constant)
             and node.value.args[0].value == kind]
    assert len(found) == 1, f"anchor lost: {anchor} ({len(found)} StatePublisher({kind!r}))"
    return found[0]


def _every_publish_sends(tree: ast.AST, receiver: str, payload: str, anchor: str) -> None:
    """Every publish on `receiver` sends the anchored payload expression, and one does."""
    firsts = _publish_firsts(tree, receiver)
    assert firsts, f"anchor lost: {anchor} (no {receiver}.publish)"
    other = [ast.unparse(arg) if arg is not None else "<nothing>" for arg in firsts
             if arg is None or ast.unparse(arg) != payload]
    assert not other, (f"{anchor}: {receiver}.publish sends {other}, not the anchored {payload}; "
                       "a payload the guard does not read can carry any key")


def _parent_of(tree: ast.AST, node: ast.AST) -> ast.AST:
    return _parents(tree).get(node)


def _loads(scope: ast.AST, var: str) -> list:
    """Every read of `var` (a name or `self.<attr>`) in `scope`."""
    return [node for node in ast.walk(scope)
            if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load)
            and ast.unparse(node) == var]


def _is_test_of(node: ast.AST, parent: ast.AST) -> bool:
    """`not var`, `var is None`, `var is not None`: a check that hands nothing on."""
    if isinstance(parent, ast.UnaryOp) and isinstance(parent.op, ast.Not):
        return True
    return (isinstance(parent, ast.Compare) and parent.left is node
            and all(isinstance(op, (ast.Is, ast.IsNot)) for op in parent.ops)
            and all(isinstance(c, ast.Constant) and c.value is None for c in parent.comparators))


def _no_escape(tree: ast.AST, scope: ast.AST, var: str, receiver: str, anchor: str) -> None:
    """The payload `var` is used only in ways the guard reads: a subscript, `.get(...)`, an
    in-place change `_writes` judges, `len()` or `dict()` of it, a check, or the first
    argument of `<receiver>.publish(...)`. An alias, a helper, a lambda or `dict.update(var,
    ...)` hands it to code the guard does not follow, and fails, and so does a method of it
    read without being called on the spot (`change = payload.update`). Named boundary: a
    write reached without naming the variable (`self.__dict__["_doc_state"]`, `vars(self)`,
    `setattr` or `getattr` with a computed name, `exec`) is not followed; no producer uses one,
    and each would be a deliberate evasion rather than a slip."""
    bad = []
    for node in _loads(scope, var):
        parent = _parent_of(tree, node)
        grand = _parent_of(tree, parent)
        if isinstance(parent, ast.Subscript) and parent.value is node:
            continue
        # A method of the payload counts only as the direct target of its call: then
        # `_writes` judges a mutator by its arguments, and `.get(...)` is a read. The bound
        # method read any other way (`change = payload.update`) would be called where the
        # guard does not look.
        if (isinstance(parent, ast.Attribute) and parent.value is node
                and (parent.attr in _MUTATORS or parent.attr == "get")
                and isinstance(grand, ast.Call) and grand.func is parent):
            continue
        if isinstance(parent, ast.Call) and node in parent.args and (
                ast.unparse(parent.func) in ("len", "dict")
                or (isinstance(parent.func, ast.Attribute) and parent.func.attr == "publish"
                    and ast.unparse(parent.func.value) == receiver and parent.args[0] is node)):
            continue
        if _is_test_of(node, parent):
            continue
        bad.append(f"line {node.lineno}: {ast.unparse(parent)}")
    assert not bad, f"{anchor}: {var} escapes the guard: {bad}"


def _publisher_stays(tree: ast.AST, scope: ast.AST, receiver: str, anchor: str) -> None:
    """The publisher is used only as `<receiver>.publish(...)` (or checked for None): an
    alias, `getattr(<receiver>, "publish")` or a helper that is handed it could publish a
    payload no anchor reads."""
    bad = []
    for node in _loads(scope, receiver):
        parent = _parent_of(tree, node)
        if (isinstance(parent, ast.Attribute) and parent.attr == "publish"
                and isinstance(_parent_of(tree, parent), ast.Call)
                and _parent_of(tree, parent).func is parent):
            continue
        if _is_test_of(node, parent):
            continue
        bad.append(f"line {node.lineno}: {ast.unparse(parent)}")
    assert not bad, f"{anchor}: the publisher {receiver} escapes the guard: {bad}"


def _payload_keys(rel: str, kind: str, func_name: str) -> set:
    """The `payload = {...}` anchors (coder, research): the literal is built once, never
    written again, and is what every publish of the view's publisher sends."""
    anchor = f"{rel} {func_name} payload"
    tree = _tree_of(rel)
    func = _function(tree, func_name, anchor)
    keys = _keys(_assigned_dict(func, "payload", anchor), anchor)
    _built_once(func, "payload", anchor)
    receiver = _publisher_of(tree, kind, anchor)
    _no_escape(tree, func, "payload", receiver, anchor)
    _publisher_stays(tree, tree, receiver, anchor)
    _every_publish_sends(tree, receiver, "payload", anchor)
    return keys


def _coder_keys() -> set:
    return _payload_keys("vaf/tools/coder.py", "coder_state", "_emit_coder_state")


def _research_keys() -> set:
    return _payload_keys("vaf/tools/research_agent.py", "research_state", "_emit_research_state")


def _document_keys() -> set:
    anchor = "vaf/tools/document_agent.py self._doc_state = {...}"
    tree = _tree_of("vaf/tools/document_agent.py")
    keys = _keys(_assigned_dict(tree, "self._doc_state", anchor), anchor)
    # The state is built once and then updated in place across the run, so a later write is
    # allowed, but only with a literal key the literal already holds: the publisher sends
    # the whole dict.
    binds, later = _writes(tree, "self._doc_state", anchor)
    assert binds == 1, f"{anchor}: self._doc_state is bound {binds} times, expected once"
    extra = later - keys
    assert not extra, f"{anchor}: keys written later that the literal does not hold: {extra}"
    _no_escape(tree, tree, "self._doc_state", "", anchor)
    # The publish copies the state through two local aliases in _emit_doc_state, and
    # _on_section_stream bumps a word count through a third. Every `getattr(self,
    # "_doc_state")` is such an alias, held to the same rules, or a direct `.get(...)` read.
    emit_anchor = "vaf/tools/document_agent.py _emit_doc_state"
    emit = _function(tree, "_emit_doc_state", emit_anchor)
    assert _publisher_of(tree, "document_state", anchor) == "self._doc_pub"
    aliases = {"_doc_state": [], "_doc_pub": []}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and ast.unparse(node.func) == "getattr"
                and len(node.args) >= 2 and ast.unparse(node.args[0]) == "self"
                and isinstance(node.args[1], ast.Constant) and node.args[1].value in aliases):
            continue
        parent = _parent_of(tree, node)
        grand = _parent_of(tree, parent)
        if (node.args[1].value == "_doc_state" and isinstance(parent, ast.Attribute)
                and parent.attr == "get" and isinstance(grand, ast.Call) and grand.func is parent):
            continue
        assert (isinstance(parent, ast.Assign) and len(parent.targets) == 1
                and isinstance(parent.targets[0], ast.Name)), (
            f"{anchor}: {ast.unparse(parent)} at line {node.lineno} hands the state on")
        func = next(up for up in _ancestors(tree, parent)
                    if isinstance(up, (ast.FunctionDef, ast.AsyncFunctionDef)))
        aliases[node.args[1].value].append((parent.targets[0].id, func))
    assert [(name, func.name) for name, func in aliases["_doc_pub"]] == [("pub", "_emit_doc_state")], (
        f"anchor lost: {emit_anchor} (pub = getattr(self, '_doc_pub', None))")
    assert ("state", emit) in aliases["_doc_state"], (
        f"anchor lost: {emit_anchor} (state = getattr(self, '_doc_state', None))")
    for name, func in aliases["_doc_state"]:
        where = f"vaf/tools/document_agent.py {func.name}"
        binds, later = _writes(func, name, where)
        assert binds == 1, f"{where}: {name} is bound {binds} times, expected once"
        assert not later - keys, f"{where}: keys written through {name}: {later - keys}"
        _no_escape(tree, func, name, "pub" if func is emit else "", where)
    _built_once(emit, "state", emit_anchor)
    _built_once(emit, "pub", emit_anchor)
    _publisher_stays(tree, emit, "pub", emit_anchor)
    _publisher_stays(tree, tree, "self._doc_pub", anchor)
    _every_publish_sends(tree, "pub", "dict(state)", emit_anchor)
    assert not _publish_firsts(tree, "self._doc_pub"), (
        f"{anchor}: a publish on self._doc_pub that bypasses _emit_doc_state")
    return keys


def _ancestors(tree: ast.AST, node: ast.AST):
    while node is not None:
        node = _parent_of(tree, node)
        if node is not None:
            yield node


def _librarian_keys() -> set:
    anchor = "vaf/tools/librarian.py _build_librarian_state return {...}"
    tree = _tree_of("vaf/tools/librarian.py")
    func = _function(tree, "_build_librarian_state", anchor)
    returned = [node.value for node in _own_returns(func) if isinstance(node.value, ast.Dict)]
    assert len(returned) == 1, f"anchor lost: {anchor} ({len(returned)} returned dicts)"
    others = [node.lineno for node in _own_returns(func) if not isinstance(node.value, ast.Dict)]
    assert not others, f"{anchor}: a return that is not the literal at lines {others}"
    emit_anchor = "vaf/tools/librarian.py _emit_librarian_state state[...]"
    emit = _function(tree, "_emit_librarian_state", emit_anchor)
    binds, stamped = _writes(emit, "state", emit_anchor)
    assert binds == 1 and stamped, f"anchor lost: {emit_anchor}"
    receiver = _publisher_of(tree, "librarian_state", anchor)
    _no_escape(tree, emit, "state", receiver, emit_anchor)
    _publisher_stays(tree, tree, receiver, anchor)
    _every_publish_sends(tree, receiver, "state", emit_anchor)
    return _keys(returned[0], anchor) | stamped


def _browser_keys() -> set:
    anchor = "vaf/tools/browser_agent.py _build_browser_state return {...}"
    tree = _tree_of("vaf/tools/browser_agent.py")
    func = _function(tree, "_build_browser_state", anchor)
    returned = [node.value for node in _own_returns(func) if isinstance(node.value, ast.Dict)]
    assert len(returned) == 1, f"anchor lost: {anchor} ({len(returned)} returned dicts)"
    others = [node.lineno for node in _own_returns(func) if not isinstance(node.value, ast.Dict)]
    assert not others, f"{anchor}: a return that is not the literal at lines {others}"
    # The port's publish is only ever called here: an alias of it could send browser_state
    # under a name the scan below does not know.
    handed = [f"line {node.lineno}: {ast.unparse(_parent_of(tree, node))}"
              for node in ast.walk(tree)
              if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load)
              and (node.id if isinstance(node, ast.Name) else node.attr) == "publish"
              and not (isinstance(_parent_of(tree, node), ast.Call)
                       and _parent_of(tree, node).func is node)]
    assert not handed, f"{anchor}: publish escapes the guard: {handed}"
    # Every browser_state the module publishes is that function's result, passed straight on.
    sent = [node.args[2] if len(node.args) > 2 else None for node in ast.walk(tree)
            if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == "publish"
            and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "browser_state"]
    assert sent, f"anchor lost: {anchor} (no publish of browser_state)"
    other = [ast.unparse(arg) if arg is not None else "<nothing>" for arg in sent
             if not (isinstance(arg, ast.Call)
                     and ast.unparse(arg.func).split(".")[-1] == "_build_browser_state")]
    assert not other, f"{anchor}: browser_state published from {other}, not the anchored builder"
    return _keys(returned[0], anchor)


def _literal_publishes(rel: str, kind: str, anchor: str) -> list:
    """The keys of every frame the module's one `StatePublisher("<kind>")` publishes: the
    publisher is used only as `.publish`, and every publish is a dict literal whose keys are
    declared."""
    tree = _tree_of(rel)
    receiver = _publisher_of(tree, kind, anchor)
    _publisher_stays(tree, tree, receiver, anchor)
    firsts = _publish_firsts(tree, receiver)
    assert firsts, f"anchor lost: {anchor}"
    # Each frame is a literal at the call: a variable there could carry any key.
    other = [ast.unparse(arg) if arg is not None else "<nothing>" for arg in firsts
             if not isinstance(arg, ast.Dict)]
    assert not other, f"{anchor}: {receiver}.publish sends {other}, not a literal frame"
    frames = [_keys(arg, anchor) for arg in firsts]
    declared = set(VAF_LIVE_VIEW_FIELDS[kind])
    for frame in frames:
        assert frame <= declared, f"{anchor}: a frame sends undeclared keys {frame - declared}"
    return frames


def _learn_keys() -> set:
    anchor = "vaf/tools/learn_job.py run_learn_job publisher.publish({...})"
    _function(_tree_of("vaf/tools/learn_job.py"), "run_learn_job", anchor)
    return set().union(*_literal_publishes("vaf/tools/learn_job.py", "learn_state", anchor))


# The files that publish `subagent_update`: the chat runner's window lines, the spawn in the
# parent of a piped child (through its pass-through `_send_web_update`, pinned in
# tests/test_frame_payload_fields.py), the research agent's progress, `vaf subagent run`'s
# status line and the coder's live editor feed.
_SUBAGENT_UPDATE_FILES = frozenset({
    "vaf/cli/cmd/subagent.py", "vaf/core/headless_runner.py", "vaf/core/platform.py",
    "vaf/tools/coder.py", "vaf/tools/research_agent.py",
})


def _subagent_update_keys() -> set:
    """Two feeds under one type: the window's lines, literals at their calls (the generic scan
    reads them and raises on a site it cannot read), and the coder's live editor, whose
    `StatePublisher` publishes only literals. MUTATIONS: revert vaf/cli/cmd/subagent.py to
    `data.update(...)` - red, naming subagent.py; add `"elapsed": 0` to the coder's
    `_code_pub.publish({...})` - red."""
    coder = "vaf/tools/coder.py"
    publisher = (coder, "StatePublisher")
    sites, excused = frame_producers("subagent_update", {publisher})
    assert excused == {publisher}, (
        f"anchor lost: {coder} StatePublisher('subagent_update') (excused {sorted(excused)})")
    stray = [where for where, _ in sites if where.rsplit(":", 1)[0] not in _SUBAGENT_UPDATE_FILES]
    assert not stray, (
        f"subagent_update is built at {stray}, outside its anchored files; extend "
        "_SUBAGENT_UPDATE_FILES (tests/test_live_view_wire_types.py) for the new site")
    frames = [set(keys) for _, keys in sites]
    frames += _literal_publishes(coder, "subagent_update",
                                 f"{coder} _emit_live_code _code_pub.publish({{...}})")
    return set().union(*frames)


def _screenshot_loop_keys(kind: str):
    """The browser agent's screenshot loop publishes its two views as literals at the call;
    the generic producer scan reads them, and each publish must be one: a site whose keys it
    cannot read raises there, so none is left out of the union. MUTATION: add
    `publish(None, "browser_frame_update", payload)` (or the step line's) beside the literal -
    red, naming the line."""
    rel = "vaf/tools/browser_agent.py"

    def keys() -> set:
        sites, _ = frame_producers(kind, files={rel})
        assert sites, f"anchor lost: {rel} publish(None, {kind!r}, {{...}})"
        return set().union(*(site_keys for _, site_keys in sites))
    return frozenset({rel}), keys


BI = "vaf/core/browser_interactive.py"
WEB = "vaf/harness/web_server.py"
# The lease manager's methods whose result is a lease state: the two that build one from the
# lease or the run's watch grant, and the three that answer a start or a stop.
_LEASE_METHODS = frozenset({"_payload", "_agent_payload", "_start_locked", "start", "stop"})
# The keys only a lease state has; `status`, `reason` and `saving` are common words.
_LEASE_ONLY_KEYS = frozenset({"streamPath", "viewerConnected", "resumable"})
PROGRESS = "vaf/core/progress.py"


def _declared_lease_types(tree: ast.Module) -> set:
    """The ids of the nodes of the one dict that declares the lease state's value types (the
    `browser_interactive_state` entry of `VAF_LIVE_VIEW_FIELD_TYPES` in vaf/core/progress.py):
    a declaration of the fields, never a state."""
    found = []
    for node in tree.body:
        targets = (node.targets if isinstance(node, ast.Assign) else [node.target]
                   if isinstance(node, ast.AnnAssign) else [])
        if not any(isinstance(t, ast.Name) and t.id == "VAF_LIVE_VIEW_FIELD_TYPES"
                   for t in targets):
            continue
        for sub in ast.walk(node):
            if isinstance(sub, ast.Dict):
                found += [value for key, value in zip(sub.keys, sub.values)
                          if isinstance(key, ast.Constant)
                          and key.value == "browser_interactive_state"
                          and isinstance(value, ast.Dict)]
    assert len(found) == 1, (f"anchor lost: {PROGRESS} declares the lease state's value types "
                             f"{len(found)} times")
    return set(map(id, ast.walk(found[0])))


def _class_method(tree: ast.Module, cls: str, name: str, anchor: str) -> ast.AST:
    classes = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == cls]
    assert len(classes) == 1, f"anchor lost: {anchor} ({len(classes)} classes named {cls})"
    found = [node for node in classes[0].body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    assert len(found) == 1, f"anchor lost: {anchor} ({len(found)} methods named {name})"
    assert not found[0].decorator_list, (
        f"{anchor}: {cls}.{name} is decorated; a decorator can change what it returns where "
        "the guard does not look")
    return found[0]


def _enclosing_function(tree: ast.AST, node: ast.AST):
    return next((up for up in _ancestors(tree, node)
                 if isinstance(up, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))), None)


def _is_lease_state_call(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "lease_state")


def _lease_value_problem(tree: ast.AST, node: ast.AST, seen: frozenset = frozenset()):
    """None when `node` is a lease value, else why not. A lease value is a `lease_state(...)`
    call, a `self.<m>(...)` call of a method of `_LEASE_METHODS`, an `IfExp` of two lease
    values, or a plain name whose every binding in its function is a lease value and that is
    never stored into or changed in place there. Named boundary: an alias of the name
    (`other = payload; other["k"] = ...`) is not followed, as a frame site's copy is not."""
    at = f"line {getattr(node, 'lineno', '?')}"
    if _is_lease_state_call(node):
        return None
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "self"
            and node.func.attr in _LEASE_METHODS):
        return None
    if isinstance(node, ast.IfExp):
        return (_lease_value_problem(tree, node.body, seen)
                or _lease_value_problem(tree, node.orelse, seen))
    if not isinstance(node, ast.Name):
        return f"{at}: {ast.unparse(node)[:80]} is no lease_state(...) call"
    if node.id in seen:
        return None
    func = _enclosing_function(tree, node)
    if func is None:
        return f"{at}: {node.id} is no local of a function"
    problems = []
    for sub in ast.walk(func):
        if isinstance(sub, ast.arg) and sub.arg == node.id:
            problems.append(f"line {sub.lineno}: {node.id} is a parameter")
        elif isinstance(sub, ast.Name) and sub.id == node.id and not isinstance(sub.ctx, ast.Load):
            parent = _parent_of(tree, sub)
            if not (isinstance(parent, ast.Assign) and parent.targets == [sub]):
                problems.append(f"line {sub.lineno}: {ast.unparse(parent)[:80]} binds {node.id}")
                continue
            why = _lease_value_problem(tree, parent.value, seen | {node.id})
            if why:
                problems.append(why)
        elif (isinstance(sub, ast.Subscript) and isinstance(sub.value, ast.Name)
              and sub.value.id == node.id and not isinstance(sub.ctx, ast.Load)):
            problems.append(f"line {sub.lineno}: {ast.unparse(_parent_of(tree, sub))[:80]} "
                            f"writes into {node.id}")
        elif (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
              and sub.func.attr in _MUTATORS and isinstance(sub.func.value, ast.Name)
              and sub.func.value.id == node.id):
            problems.append(f"line {sub.lineno}: {ast.unparse(sub)[:80]} changes {node.id}")
    return "; ".join(problems) or None


def _interactive_keys() -> set:
    """`browser_interactive_state` has one builder, `lease_state`, and every state reaches a
    browser built by it: (a) the builder's keys, with the four every state carries; (b) the
    frame is named only by the lease manager's one port publish and the web server's two direct
    replies, each a `{"type", "sessionId", **_bi_result}`; (c) `_emit` hands its argument to
    the port as it is; (d) every `_emit` argument and every return of the lease methods is a
    lease value; (e) no other code under vaf/ builds a key only a lease state has (the
    declaration of its value types in vaf/core/progress.py is no state); (f) only the
    two methods that mint a ticket pass `stream_path`, and each call of them names the grant it
    mints from (`lease=` on an `active` state, the stream of a watch state), because without one
    they read the current holder's; (g) `_bi_result` is the lease manager's verdict, as the
    start's executor function or the stop's lambda returns it. Named boundaries: (f) pins the
    keyword and that the grant is no literal None, not which grant it names or who receives the
    ticket: a refusal handed `self._payload("active", lease=prev)`, or any grant read from the
    manager's current state (`self._lease`, `self._agent_stream`, or a local bound to them),
    passes it; who receives one is carried only by the byte pins
    (tests/test_browser_interactive.py `test_every_lease_state_keeps_its_bytes` and the direct
    reply's in tests/test_live_view_server.py). The receiver of `.start`/`.stop` in (g) is not
    type-checked. MUTATIONS: `return self._payload("active")` at the other_user refusal - red
    (f); `lease=None` there, or `self._agent_payload(None)` - red (f); a literal state with
    `"owner": scope` back at the other_user refusal - red (d); a literal state in
    vaf/core/browser_pool.py, or one beside the declaration in vaf/core/progress.py - red (e);
    `state["x"] = 1` in the builder - red; decorate
    `lease_state` - red; `payload["saving"] = True` in `stop` - red (d);
    `self._emit(dict(payload), sid)` - red (d); `{**payload, "x": 1}` in `_emit`'s publish -
    red (b); `dict(payload, x=1)` there, or `payload` rebound before it - red (c); a third
    `_bi_result = {...}` - red (g); a literal returned by `_bi_start` - red (g); `"x": 1`
    beside `**_bi_result` - red (b); `stream_path=` in `give_back_elsewhere` - red (f)."""
    from _page_frames import shape_builder_keys, shape_builder_literals

    kind = "browser_interactive_state"
    common = {"status", "reason", "saving", "streamPath"}
    # (a) The builder.
    keys, returns_none = shape_builder_keys(BI, "lease_state")
    assert not returns_none, f"{BI} lease_state returns None"
    for literal in shape_builder_literals(BI, "lease_state"):
        assert literal >= common, (
            f"{BI} lease_state returns a literal without {sorted(common - literal)}; every lease "
            "state carries status, reason, saving and streamPath")
    # (b) One port publish, and the two direct replies.
    anchors = {(BI, "publish"), (WEB, "**_bi_result")}
    sites, excused = frame_producers(kind, anchors)
    assert excused == anchors, f"anchor lost: {sorted(anchors - excused)}"
    assert len(sites) == 2 and all(where.rsplit(":", 1)[0] == WEB and site == {"sessionId"}
                                   for where, site in sites), (
        f"{kind} is built at {sites}; only the web server's two direct replies may name it, "
        "each as {\"type\": ..., \"sessionId\": ..., **_bi_result}, and the lease manager "
        "publishes it through _emit alone")
    # (c) `_emit` is a pass-through.
    tree = _tree_of(BI)
    emit = _class_method(tree, "InteractiveBrowserManager", "_emit", f"{BI} _emit")
    param = emit.args.args[1].arg
    publishes = [node for node in ast.walk(emit)
                 if isinstance(node, ast.Call) and _callee_name(node) == "publish"]
    assert len(publishes) == 1, f"{BI} _emit: {len(publishes)} publish calls, expected one"
    shape = ast.unparse(publishes[0])
    assert (len(publishes[0].args) == 3
            and shape.startswith(f"publish(None, '{kind}', dict({param}), ")
            and [kw.arg for kw in publishes[0].keywords] == ["session_id"]), (
        f"{BI} _emit publishes {shape}; it must hand dict({param}) on unchanged")
    binds, later = _writes(emit, param, f"{BI} _emit")
    assert binds == 0 and not later, f"{BI} _emit changes {param} before it publishes it"
    # (d) Lease values only.
    emits = [node for node in ast.walk(tree)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
             and node.func.attr == "_emit"]
    assert len(emits) >= 9, f"anchor lost: {BI} _emit calls ({len(emits)})"
    returns = [ret for name in sorted(_LEASE_METHODS)
               for ret in _own_returns(_class_method(tree, "InteractiveBrowserManager", name,
                                                     f"{BI} {name}"))]
    bad = [why for why in (
        [_lease_value_problem(tree, call.args[0]) if call.args else
         f"line {call.lineno}: _emit() without a state" for call in emits]
        + [_lease_value_problem(tree, ret.value) if ret.value is not None else
           f"line {ret.lineno}: a bare return" for ret in returns]) if why]
    assert not bad, (
        f"{BI}: a lease state not built by lease_state: {bad}. Build it with lease_state(...) "
        "and hand it on unchanged")
    # (e) No hand-built state anywhere under vaf/, and (f) the ticket.
    builder = next(node for node in tree.body
                   if isinstance(node, ast.FunctionDef) and node.name == "lease_state")
    hand, ticket = [], []
    for path, other in _trees():
        rel = path.relative_to(ROOT).as_posix()
        inside = (set(map(id, ast.walk(builder))) if rel == BI
                  else _declared_lease_types(other) if rel == PROGRESS else set())
        for node in ast.walk(other):
            if id(node) in inside:
                continue
            found = set()
            if isinstance(node, ast.Dict):
                found = {key.value for key in node.keys if isinstance(key, ast.Constant)}
            elif (isinstance(node, ast.Subscript) and not isinstance(node.ctx, ast.Load)
                  and isinstance(node.slice, ast.Constant)):
                found = {node.slice.value}
            elif isinstance(node, ast.Call) and _callee_name(node) == "dict":
                found = {kw.arg for kw in node.keywords}
            if found & _LEASE_ONLY_KEYS:
                hand.append(f"{rel}:{node.lineno}: {ast.unparse(node)[:80]}")
            if _is_lease_state_call(node):
                func = _enclosing_function(other, node)
                for kw in node.keywords:
                    if kw.arg is None or (kw.arg == "stream_path" and not (
                            rel == BI and func is not None
                            and func.name in ("_payload", "_agent_payload"))):
                        ticket.append(f"{rel}:{node.lineno}: {ast.unparse(node)[:80]}")
    assert not hand, (
        f"a lease state built by hand: {hand}; build it with lease_state "
        f"({BI}), the one builder of {kind}")
    assert not ticket, (
        f"lease_state is handed a stream path (or a ** spread) at {ticket}; only _payload and "
        "_agent_payload mint the ticket the path carries")
    # A minting call names its grant: without one, or with a literal None, _payload("active")
    # and _agent_payload() read the manager's current lease or watch grant, whoever holds it.
    def _none(node) -> bool:
        return isinstance(node, ast.Constant) and node.value is None

    unnamed = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("_payload", "_agent_payload")):
            continue
        if node.func.attr == "_agent_payload":
            named = len(node.args) == 1 and not node.keywords and not _none(node.args[0])
        else:
            status = node.args[0] if node.args else None
            named = not (isinstance(status, ast.Constant) and status.value == "active") or any(
                kw.arg == "lease" and not _none(kw.value) for kw in node.keywords)
            named = named and isinstance(status, ast.Constant)
        if not named:
            unnamed.append(f"line {node.lineno}: {ast.unparse(node)[:80]}")
    assert not unnamed, (
        f"{BI}: a state that may carry a ticket without naming the grant it is minted from: "
        f"{unnamed}; hand _payload(\"active\", lease=...) the lease and _agent_payload the "
        "stream it shows")
    # (g) The direct reply spreads the manager's verdict.
    web = _tree_of(WEB)
    replies = [node for node in ast.walk(web)
               if isinstance(node, ast.Dict) and any(
                   isinstance(k, ast.Constant) and k.value == "type"
                   and isinstance(v, ast.Constant) and v.value == kind
                   for k, v in zip(node.keys, node.values))]
    holders = {id(_enclosing_function(web, node)) for node in replies}
    assert len(replies) == 2 and len(holders) == 1, f"anchor lost: {WEB} the two direct replies"
    endpoint = _enclosing_function(web, replies[0])
    anchor = f"{WEB} {endpoint.name} _bi_result"
    stores = [node for node in ast.walk(endpoint)
              if isinstance(node, ast.Name) and node.id == "_bi_result"
              and not isinstance(node.ctx, ast.Load)]
    assert len(stores) == 2, f"{anchor}: bound {len(stores)} times, expected the start and stop"
    for store in stores:
        assign = _parent_of(web, store)
        value = assign.value if isinstance(assign, ast.Assign) else None
        call = value.value if isinstance(value, ast.Await) else None
        ok = (isinstance(assign, ast.Assign) and assign.targets == [store]
              and isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
              and call.func.attr == "run_in_executor" and len(call.args) == 2
              and not call.keywords and isinstance(call.args[0], ast.Constant)
              and call.args[0].value is None)
        runner = call.args[1] if ok else None
        ok = ok and ((isinstance(runner, ast.Name) and runner.id == "_bi_start")
                     or (isinstance(runner, ast.Lambda) and isinstance(runner.body, ast.Call)
                         and isinstance(runner.body.func, ast.Attribute)
                         and runner.body.func.attr == "stop"))
        assert ok, (f"{anchor}: line {store.lineno} binds it to "
                    f"{ast.unparse(assign)[:120]}; bind it only to the lease manager's verdict, "
                    "`await <loop>.run_in_executor(None, _bi_start)` or a lambda calling .stop()")
    binds, later = _writes(endpoint, "_bi_result", anchor)
    assert binds == 2 and not later, f"{anchor}: keys written into it: {sorted(later)}"
    starts = [node for node in ast.walk(endpoint)
              if isinstance(node, ast.FunctionDef) and node.name == "_bi_start"]
    assert len(starts) == 1 and not starts[0].decorator_list, f"anchor lost: {anchor} _bi_start"
    wrong = [f"line {ret.lineno}: {ast.unparse(ret)[:80]}" for ret in _own_returns(starts[0])
             if not (_is_lease_state_call(ret.value) or (
                 isinstance(ret.value, ast.Call) and isinstance(ret.value.func, ast.Attribute)
                 and ret.value.func.attr == "start"))]
    assert not wrong, f"{anchor}: _bi_start returns a state not built by lease_state: {wrong}"
    return set(keys)


def _callee_name(call: ast.Call) -> str:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


# The producer of each declared view: the files its producer sites must be in, and the
# function that reads the keys it builds.
_PRODUCERS = {
    "coder_state": (frozenset({"vaf/tools/coder.py"}), _coder_keys),
    "research_state": (frozenset({"vaf/tools/research_agent.py"}), _research_keys),
    "document_state": (frozenset({"vaf/tools/document_agent.py"}), _document_keys),
    "librarian_state": (frozenset({"vaf/tools/librarian.py"}), _librarian_keys),
    "browser_state": (frozenset({"vaf/tools/browser_agent.py"}), _browser_keys),
    "learn_state": (frozenset({"vaf/tools/learn_job.py"}), _learn_keys),
    "browser_frame_update": _screenshot_loop_keys("browser_frame_update"),
    "browser_step_update": _screenshot_loop_keys("browser_step_update"),
    "subagent_update": (_SUBAGENT_UPDATE_FILES, _subagent_update_keys),
    "browser_interactive_state": (frozenset({BI}), _interactive_keys),
}


def test_every_declared_view_has_a_producer_anchor() -> None:
    assert set(_PRODUCERS) == set(VAF_LIVE_VIEW_FIELDS)


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_every_producer_builds_exactly_the_declared_fields(kind: str) -> None:
    """The keys the producer literally builds are the declared set, no more, no fewer; the
    literal is the whole payload (no later store, update or setdefault on it), and every
    publish of the view sends it. MUTATIONS: add "elapsed": 0 to coder.py's payload - red;
    `payload["elapsed"] = 1` after it - red; delete "loop" from research_agent.py's payload -
    red; rename _build_browser_state - red, "anchor lost"; `publisher.publish(_x)` in
    learn_job.py - red; a second `_coder_pub.publish({...})` - red; `change = payload.update;
    change({...})` - red."""
    built = _PRODUCERS[kind][1]()
    declared = set(VAF_LIVE_VIEW_FIELDS[kind])
    assert built == declared, (
        f"{kind}: the producer builds {sorted(built - declared)} beyond the declaration and "
        f"misses {sorted(declared - built)}. Change VAF_LIVE_VIEW_FIELDS in vaf/core/progress.py "
        "and forward the field in web/app/page.tsx in the same change.")


# ── the objects inside the views ─────────────────────────────────────────────
#
# Every non-empty dict literal of each builder: a shape's name once per literal that builds one
# of its objects with exactly its fields, or the literal's own key set where it is something
# else, the frame's payload or a named exception.
_RESEARCH = "vaf/tools/research_agent.py"
_DOCUMENT = "vaf/tools/document_agent.py"
_LIBRARIAN = "vaf/tools/librarian.py"
_CODER = "vaf/tools/coder.py"
_LOCAL_DRIVE = frozenset(_VIEW_ALWAYS["librarian_drive"])
_ELEMENT_BUILDERS = {
    (_RESEARCH, "run"): [
        "research_section", "research_source", frozenset(_DECLARED["research_state"]),
        # The run's own state behind the payload, and the flag of the opened report's tab.
        frozenset(_DECLARED["research_state"] - {"sectionsHtml"} | {"sectionsHtml_ref"}),
        frozenset({"done", "ok"})],
    (_DOCUMENT, "_generate_document"): [
        "document_section", frozenset(_DECLARED["document_state"]),
        # What the plan sets of the state, and the update of a section that is done.
        frozenset({"docType", "format", "sections", "stage", "title", "wordsTarget"}),
        frozenset({"status", "words"})],
    (_DOCUMENT, "_on_section_stream"): [],
    (_DOCUMENT, "_resolve_placeholders"): ["document_placeholder"],
    (_LIBRARIAN, "_build_librarian_state"): [
        "librarian_location", "librarian_top_folder", "librarian_search", "librarian_search",
        "librarian_folder", "librarian_file_type", "librarian_folder_entry",
        *["librarian_activity"] * 5,
        # The cloud drive says that it is connected; the disk and the home folder do not.
        "librarian_drive", _LOCAL_DRIVE, _LOCAL_DRIVE,
        frozenset(_DECLARED["librarian_state"] - {"stage"})],
    (_CODER, "_build_file_tree"): ["coder_file"],
    (_CODER, "_build_git_state"): ["coder_git", "coder_commit"],
    (_CODER, "_task_rows"): ["coder_task"],
    (_CODER, "_guard_event"): ["coder_guard"],
    (_CODER, "_emit_coder_state"): ["coder_phase", frozenset(_DECLARED["coder_state"])],
    ("vaf/tools/browser_agent.py", "_build_browser_state"): [
        "browser_action", frozenset(_DECLARED["browser_state"])],
}
# Every write by a literal key in those builders, as `(receiver, key)`: into an object of the
# named shape after its literal made it, or (None) into something that is no such object.
_ELEMENT_WRITES = {
    (_RESEARCH, "run"): {
        ("sections[idx0]", "status"): "research_section",
        ("sections[idx0]", "words"): "research_section",
        ("section", "words"): "research_section",
        **{("_rs_state", key): None for key in ("loop", "sections", "sectionsHtml_ref", "stage",
                                                "topic", "wordsTarget")},
        ("open_result", "done"): None, ("open_result", "ok"): None},
    (_DOCUMENT, "_generate_document"): {
        ("self._doc_state['sections'][i - 1]", "status"): "document_section",
        **{("self._doc_state", key): None for key in ("placeholders", "savePath", "stage")}},
    (_DOCUMENT, "_on_section_stream"): {
        ("state['sections'][idx]", "words"): "document_section"},
    (_CODER, "_build_git_state"): {("state", "branch"): "coder_git",
                                   ("state", "dirty"): "coder_git"},
}


def _literals_of(rel: str, name: str) -> list:
    """`(key set, dict node)` of every non-empty dict literal in the one function `name`. A dict
    made another way hides its keys and is refused: a call of `dict`, and a dict comprehension
    that is an element of a list or handed to a call by position (`.append`)."""
    anchor = f"{rel} {name}"
    tree = _tree_of(rel)
    func = _function(tree, name, anchor)
    hidden = [f"line {node.lineno}: {ast.unparse(node)[:80]}" for node in ast.walk(func)
              if (isinstance(node, ast.Call) and ast.unparse(node.func) == "dict")
              or (isinstance(node, ast.DictComp)
                  and isinstance(_parent_of(tree, node), (ast.List, ast.ListComp, ast.Call)))]
    assert not hidden, f"{anchor}: objects whose keys the guard does not read: {hidden}"
    return [(frozenset(_keys(node, anchor)), node) for node in ast.walk(func)
            if isinstance(node, ast.Dict) and node.keys]


def _step_literals() -> list:
    """`(where, dict node)` of every step a `subagent_update` producer sends: each value of
    `steps` is a list display of step literals (or empty), the name `steps`, whose every binding
    in its function is such a display and whose only other change is `.append(<step literal>)`,
    or the runner's `subagent_last_steps.get(sid, [])`, where every store is such a `steps`."""
    values = frame_producer_values("subagent_update", {(_CODER, "StatePublisher")})
    steps, bad = [], []
    runner = "vaf/core/headless_runner.py"

    def display(where, node) -> None:
        if isinstance(node, ast.List) and all(isinstance(e, ast.Dict) for e in node.elts):
            steps.extend((where, e) for e in node.elts)
        else:
            bad.append(f"{where}: {ast.unparse(node)[:80]}")

    seen = set()
    for where, rel, key, value in values:
        if key != "steps":
            continue
        tree = _tree_of(rel)
        if isinstance(value, ast.List):
            display(where, value)
        elif rel == runner and ast.unparse(value) == "subagent_last_steps.get(sid, [])":
            stores = [node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                      and ast.unparse(node.targets[0]).startswith("subagent_last_steps[")]
            assert stores, f"anchor lost: {rel} subagent_last_steps[sid] = steps"
            bad += [f"{rel}:{node.lineno}: {ast.unparse(node)[:80]}" for node in stores
                    if ast.unparse(node.value) != "steps"]
        elif isinstance(value, ast.Name) and value.id == "steps":
            func = _enclosing_function(tree, value)
            if (rel, func.lineno) in seen:
                continue
            seen.add((rel, func.lineno))
            for node, text in name_bindings(func, "steps"):
                parent = _parent_of(tree, node)
                if isinstance(parent, ast.Assign) and parent.targets == [node]:
                    display(f"{rel}:{parent.lineno}", parent.value)
                else:
                    bad.append(f"{rel}: {text}")
            for node in ast.walk(func):
                if (isinstance(node, ast.Subscript) and ast.unparse(node.value) == "steps"
                        and not isinstance(node.ctx, ast.Load)):
                    bad.append(f"{rel}:{node.lineno}: {ast.unparse(_parent_of(tree, node))[:80]}")
                if (isinstance(node, ast.Attribute) and ast.unparse(node.value) == "steps"):
                    call = _parent_of(tree, node)
                    if (node.attr == "append" and isinstance(call, ast.Call)
                            and call.func is node and len(call.args) == 1
                            and isinstance(call.args[0], ast.Dict)):
                        steps.append((f"{rel}:{node.lineno}", call.args[0]))
                    else:
                        bad.append(f"{rel}:{node.lineno}: {ast.unparse(call)[:80]}")
        else:
            bad.append(f"{where}: {ast.unparse(value)[:80]}")
    assert not bad, (f"subagent_update steps the guard cannot read: {bad}; build each step as a "
                     "dict literal in the list the frame sends")
    return steps


def view_element_literals() -> list:
    """`(where, shape, dict node)` of every literal that builds an object inside a live view, for
    the guard of its keys here and of its values in tests/test_payload_value_types.py."""
    out = []
    for (rel, name), built in _ELEMENT_BUILDERS.items():
        shape_of = {frozenset(_VIEW_SHAPES[item]): item for item in built
                    if isinstance(item, str)}
        shape_of |= {_LOCAL_DRIVE: "librarian_drive"} if _LOCAL_DRIVE in built else {}
        out += [(f"{rel}:{node.lineno}", shape_of[keys], node)
                for keys, node in _literals_of(rel, name) if keys in shape_of]
    return out + [(where, "subagent_step", node) for where, node in _step_literals()]


def test_the_view_elements_are_built_from_their_shapes() -> None:
    """Every object inside a live view is built by a literal with exactly its shape's keys
    (`_ELEMENT_BUILDERS` lists every literal of every builder), and a key written into one
    afterwards is one of them. MUTATIONS: add `"mode": 1` to the file tree literal in
    vaf/tools/coder.py - red; rename `msg` in `_build_git_state` - red; drop `description` from
    vaf/core/platform.py's failed step - red; add `section["note"] = ""` beside the word count in
    vaf/tools/research_agent.py - red; `steps.append(dict(...))` in the chat runner - red."""
    for (rel, name), built in _ELEMENT_BUILDERS.items():
        expected = Counter(frozenset(_VIEW_SHAPES[item]) if isinstance(item, str) else item
                           for item in built)
        found = Counter(keys for keys, _ in _literals_of(rel, name))
        beyond = [sorted(keys) for keys in found - expected]
        missing = [sorted(keys) for keys in expected - found]
        assert found == expected, (
            f"{rel} {name} builds objects with the keys {beyond} and no longer those with "
            f"{missing}; an object inside a live view has exactly its shape's fields "
            "(VAF_LIVE_VIEW_SHAPE_TYPES in vaf/core/progress.py): change the shape and the "
            "window in the same change, or list a literal that is no such object in "
            "_ELEMENT_BUILDERS")
        func = _function(_tree_of(rel), name, f"{rel} {name}")
        writes = _ELEMENT_WRITES.get((rel, name), {})
        done = {(ast.unparse(node.value), node.slice.value) for node in ast.walk(func)
                if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store)
                and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str)}
        assert done == set(writes), (
            f"{rel} {name} writes {sorted(done ^ set(writes))} other than _ELEMENT_WRITES lists")
        for (receiver, key), shape in writes.items():
            assert shape is None or key in _VIEW_SHAPES[shape], (
                f"{rel} {name} writes {key!r} into a {shape} ({receiver}), which has no such "
                "field")
    steps = _step_literals()
    files = Counter(where.rsplit(":", 1)[0] for where, _ in steps)
    assert files == {_RESEARCH: 1, "vaf/core/headless_runner.py": 2, "vaf/core/platform.py": 3}, (
        f"the step literals moved: {dict(files)}")
    for where, node in steps:
        keys = _keys(node, where)
        assert keys == _VIEW_SHAPES["subagent_step"], (
            f"{where}: a step with {sorted(keys)}, not {sorted(_VIEW_SHAPES['subagent_step'])}")
    built = {shape for _, shape, _ in view_element_literals()}
    assert built == set(_VIEW_SHAPES), f"shapes nothing builds: {set(_VIEW_SHAPES) - built}"


def test_a_view_shape_requires_what_every_builder_builds() -> None:
    """A field of an object inside a live view is required exactly when every literal that builds
    the object holds it: a reader may rely on it then, and must guard it otherwise. MUTATIONS:
    `"connected": False` on both local drives in vaf/tools/librarian.py - red (it is always there
    then); drop the `?` of `librarian_drive.connected` in vaf/core/progress.py - red; write
    `"str?"` for `coder_task.title` - red."""
    from vaf.harness.ws_protocol import SHAPE_REQUIRED

    common: dict = {}
    for where, shape, node in view_element_literals():
        keys = _keys(node, where)
        common[shape] = common.get(shape, keys) & keys
    off = {shape: sorted(keys ^ SHAPE_REQUIRED[shape]) for shape, keys in common.items()
           if keys != SHAPE_REQUIRED[shape]}
    assert not off, (
        f"presence declared and built differ: {off}; in VAF_LIVE_VIEW_SHAPE_TYPES "
        "(vaf/core/progress.py) a field ends in `?` exactly when a literal that builds the "
        "object leaves it out")


def test_every_producer_site_of_a_declared_view_is_anchored() -> None:
    """A second producer of a declared view would send fields no anchor reads.
    MUTATION: add StatePublisher("research_state") to another module under vaf/tools - red."""
    produced = _produced_types()
    for kind, (files, _) in sorted(_PRODUCERS.items()):
        sites = produced.get(kind, [])
        assert sites, f"{kind}: no producer site found"
        stray = [site for site in sites if site.rsplit(":", 1)[0] not in files]
        assert not stray, (
            f"{kind} is produced at {stray}, outside its anchored producers {sorted(files)}; "
            "the field guard reads only the anchor, so extend _PRODUCERS for the new site")


# The page scan's rows: a snippet, the fields it reads, whether it holds an unnamed read.
_SCAN_ROWS = [
    ("phases: Array.isArray(data.phases) ? data.phases : []", {"phases"}, False),
    # The fallback plus a string that only names the field: the field is dropped.
    ("phases: prev.coder?.phases ?? [], _s: 'data.phases',", set(), False),
    ('console.debug("data[\'phases\']"); x: prev.x', set(), False),
    ("phases: prev.coder?.phases ?? [], // data.phases", set(), False),
    ("phases: prev.coder?.phases ?? [], /* data.phases */", set(), False),
    ("label: `data.phases ${n}`", set(), False),
    ("label: `step ${data.step} of ${data.maxSteps}`", {"step", "maxSteps"}, False),
    ("label: `${ok ? 'data.x' : data.y} ${`${data.z}`}`", {"y", "z"}, False),
    ("label: `${ {a: data.a}.a }` + data.b", {"a", "b"}, False),
    ("x: data['phases'], y: data?.['loop'], z: data?.stage", {"phases", "loop", "stage"}, False),
    ("url: 'http://host' + data.url, q: \"it's\" + data.task", {"url", "task"}, False),
    ("x: data[key]", set(), True),
    ("x: data['a-b']", set(), True),
    ("x: {...data}", set(), True),
    ("const { stage } = data;", set(), True),
    # An alias of the frame: its reads `d.x` are not followed, so it is refused.
    ("const d: any = data; console.log(d.waited);", set(), True),
    ("let d = data;", set(), True),
    ("d = data;", set(), True),
    ("const d = data", set(), True),
    ("const d: Record<string, any> = data;", set(), True),
    ("var d = data, e = 1;", set(), True),
    ("const ok = data.ok; const two = data?.two;", {"ok", "two"}, False),
    ("if (x === data) {} if (y == data) {} if (z !== data) {}", set(), False),
    # A test of the frame after an `=` is no alias, with or without a space before the operator.
    ("const ok = data !== undefined;", set(), False),
    ("const ok = data === undefined;", set(), False),
    ("const ok = data == null;", set(), False),
    ("const absent = data===null;", set(), False),
    ("const y = data ? 1 : 2;", set(), False),
    ("const ok = data .ok;", {"ok"}, False),
    ("const dd = data\n  .ok;", {"ok"}, False),
    # Named boundary (page_reads): an alias through a cast or a non-null assertion is not seen.
    ("const d = data as any;", set(), False),
    ("const d = data!;", set(), False),
    # Named boundary too: an alias ended by a line break, and one with a fallback.
    ("const d = data\nconsole.log(d.waited)", set(), False),
    ("let d = data\nd.x = 1", set(), False),
    ("const d = data ?? {};", set(), False),
    ("x: meta.data.x, y: metadata.y", set(), False),
]


@pytest.mark.parametrize("text,reads,unreadable", _SCAN_ROWS)
def test_the_page_scan_reads_code_only(text: str, reads: set, unreadable: bool) -> None:
    """A field named in a comment, a string or a template's text is no read; a real read in
    any spelling is. MUTATIONS: keep string text in _code_text - the string rows go red;
    drop the `${...}` expressions with the template text - the template rows go red."""
    assert _reads_of(text) == reads
    assert bool(_unreadable_of(text)) is unreadable


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_the_page_forwards_every_declared_field(kind: str) -> None:
    """A field named only in a comment or a string is no read. MUTATIONS: delete the `phases:`
    line of the coder_state branch - red; keep it as `phases: prev.coder?.phases ?? [], //
    data.phases` or with `_s: 'data.phases'` beside it - red; add "elapsed" to the
    declaration and to coder.py's payload but not to the page - red."""
    unread = PAGE_UNREAD.get(kind, frozenset())
    missing = set(VAF_LIVE_VIEW_FIELDS[kind]) - unread - page_reads(kind)
    assert not missing, (
        f"web/app/page.tsx's {kind} branch does not read {sorted(missing)}: the field-by-field "
        "rebuild drops them, and the window never sees them. Read each one in the branch, or, "
        "when the page deliberately does not show it, list it with the reason in PAGE_UNREAD "
        "(tests/_page_frames.py)")


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_the_page_reads_only_declared_fields(kind: str) -> None:
    """MUTATIONS: add data.elapsedMs, data?.elapsedMs or data['elapsedMs'] to the
    research_state branch - red; read data[key] there - red."""
    unreadable = page_unreadable(kind)
    assert not unreadable, (
        f"web/app/page.tsx's {kind} branch reads the frame in a way whose field cannot be "
        f"named ({unreadable}); read each field by name, and do not alias the frame")
    stray = page_reads(kind) - set(VAF_LIVE_VIEW_FIELDS[kind]) - PAGE_EXTRAS
    assert not stray, (
        f"web/app/page.tsx's {kind} branch reads {sorted(stray)}, which the producer never "
        "sends; declare it in VAF_LIVE_VIEW_FIELDS (and build it) or drop the read")


def _window_type(window: str, head: str) -> str:
    """The body of the one type in SubAgentWindow.tsx that starts with `head`, up to the line
    that closes it."""
    assert window.count(head) == 1, f"anchor lost: {head}"
    body = window[window.index(head) + len(head):]
    end = re.search(r"^\}(>;|;)$", body, re.M)
    assert end is not None, f"anchor lost: the end of {head}"
    return body[:end.start()]


def test_the_state_types_are_declared_views() -> None:
    """The window's five state types and the page's learn state are DeclaredView, and the
    page keeps no inline copy of them. An object inside a view is typed `ShapeObject`, so the
    web build reads its keys against the declaration too, and a nested list every builder builds is
    read without a fallback. MUTATIONS: turn CoderViewState back into a plain
    object type - red; type `tasks` as `Array<{ title: string; status: string }>` again - red;
    drop the `?? ''` of the section being written - red; write
    `cf.types ?? []` again - red."""
    window = SUBAGENT_WINDOW.read_text(encoding="utf-8")
    blocks = {"subagent_update": _window_type(window, "export type SubAgentWindowProps = {")}
    for kind, name in _WINDOW_TYPES.items():
        head = f"export type {name} = DeclaredView<'{kind}', {{"
        assert window.count(head) == 1, name
        blocks[kind] = _window_type(window, head)
    for kind, inner in _VIEW_NESTED.items():
        for field, ref in inner.items():
            shape = f"ShapeObject<'{ref.removesuffix('[]')}'>"
            # `git` is always built; the search and the opened folder are null without one.
            want = (f"{shape}[]" if ref.endswith("[]") else
                    shape if field == "git" else f"{shape} | null")
            typed = re.findall(rf"^    {field}: ([^;]*);", blocks[kind], re.M)
            assert typed == [want], (
                f"web/components/SubAgentWindow.tsx types {kind}.{field} as {typed}; write "
                f"`{field}: {want};`, the declared shape, so a key VAF does not send fails the "
                "web build")
    for kind, block in blocks.items():
        by_hand = re.findall(r"Array<\{[^\n]*", block)
        assert not by_hand, f"SubAgentWindow.tsx types objects of {kind} by hand: {by_hand}"
    for read in ("escapeHtml(writingSec.title ?? '')", "const commits = coder.git.commits;",
                 "const cfEntries: FolderRow[] = cf.entries;", "const cfTypes = cf.types;"):
        assert window.count(read) == 1, (
            f"SubAgentWindow.tsx no longer reads `{read}`; a list whose field has no `?` in its "
            "shape is always there and needs no fallback; the one of the title is for a document "
            "agent of an older version that still runs")
    page = PAGE.read_text(encoding="utf-8")
    assert "DeclaredView<'learn_state', {" in page
    assert "useState<LearnViewState | null>" in page
    head = "type SubAgentViewState = {"
    assert page.count(head) == 1
    block = page[page.index(head):]
    block = block[:block.index("\n    };\n")]
    for field, name in (("coder", "CoderViewState"), ("research", "ResearchViewState"),
                        ("document", "DocumentViewState"), ("librarian", "LibrarianViewState"),
                        ("browser", "BrowserViewState")):
        assert f"{field}: {{" not in block, f"SubAgentViewState holds an inline {field} type"
        assert f"{field}: {name} | null;" in block, field


def test_the_bridge_model_overlap_is_pinned() -> None:
    """A declared field that the sub-agent bridge model also types is a loaded gun: a value of
    another type there is a ValidationError that swallows the run's whole bridge stream
    (vaf/core/progress.py, "WHAT LOOKS LIKE A FREE FIELD IS A LOADED GUN"). The two overlaps
    today are type-safe on both sides: `browser_state.status`, `browser_step_update.line`, which
    the browser agent's sub-agent child sends over the bridge as a log record's message, all
    nine fields of `subagent_update`, the model's own reason to exist: every producer that runs
    in a child (vaf/cli/cmd/subagent.py, vaf/tools/research_agent.py, vaf/tools/coder.py) sends
    strings, and `steps` as a list, and `browser_interactive_state.status`, a string literal at
    every `lease_state` call (and at every call of `_payload`, which hands its own on).
    MUTATIONS: add `step: Optional[str] = None` or `frame: Optional[str] = None` to
    SubAgentStreamUpdate - red; add `agentType` to the subagent_update declaration and to a
    producer - red; `lease_state(str("busy"), ...)` - red."""
    from vaf.harness.web_server import SubAgentStreamUpdate

    typed = set(SubAgentStreamUpdate.model_fields) - {"type"}
    overlap = {(kind, field) for kind, fields in VAF_LIVE_VIEW_FIELDS.items()
               for field in fields if field in typed}
    window = {("subagent_update", field) for field in (
        "agentName", "code", "file", "model", "presence", "provider", "status", "steps",
        "taskId")}
    assert overlap == {("browser_state", "status"), ("browser_step_update", "line"),
                       ("browser_interactive_state", "status")} | window, (
        f"declared live-view fields that SubAgentStreamUpdate also types: {sorted(overlap)}. "
        "Read the progress.py docstring on the bridge's typed fields before adding one: a "
        "value of another type there drops every event of the run on the bridge lane.")
    # The interactive browser's status is a string at every build.
    loose = []
    for path, tree in _trees():
        rel = path.relative_to(ROOT).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            first = node.args[0]
            literal = isinstance(first, ast.Constant) and isinstance(first.value, str)
            if _is_lease_state_call(node):
                func = _enclosing_function(tree, node)
                handed = (rel == BI and func is not None and func.name == "_payload"
                          and isinstance(first, ast.Name) and first.id == "status")
                if not (literal or handed):
                    loose.append(f"{rel}:{node.lineno}: {ast.unparse(node)[:80]}")
            elif (rel == BI and isinstance(node.func, ast.Attribute)
                  and node.func.attr == "_payload" and not literal):
                loose.append(f"{rel}:{node.lineno}: {ast.unparse(node)[:80]}")
    assert not loose, (f"a browser_interactive_state status that is no string literal: {loose}; "
                       "SubAgentStreamUpdate types `status` as a string")


def _data_get_keys(node: ast.AST, name: str = "data") -> set:
    keys = set()
    for call in ast.walk(node):
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr == "get" and isinstance(call.func.value, ast.Name)
                and call.func.value.id == name and call.args
                and isinstance(call.args[0], ast.Constant)):
            keys.add(call.args[0].value)
    return keys


def test_the_terminal_panels_read_declared_fields() -> None:
    """The terminal's research and librarian panels paint from the frame itself, so a renamed
    field would leave them blank, and so would a renamed key of a section, which only the
    research panel reads inside. MUTATIONS: make ResearchPanel.apply_state read
    data.get("title") - red; make it read entry.get("target") - red."""
    tree = ast.parse(AGENT_PANELS.read_text(encoding="utf-8"))
    reads = {kind: set() for kind in VAF_LIVE_VIEW_FIELDS}
    apply_state = [node for node in ast.walk(tree)
                   if isinstance(node, ast.ClassDef) and node.name == "ResearchPanel"]
    assert len(apply_state) == 1, "anchor lost: ResearchPanel"
    method = [node for node in apply_state[0].body
              if isinstance(node, ast.FunctionDef) and node.name == "apply_state"]
    assert len(method) == 1, "anchor lost: ResearchPanel.apply_state"
    reads["research_state"] |= _data_get_keys(method[0])
    entries = [node for node in ast.walk(method[0]) if isinstance(node, ast.For)
               and ast.unparse(node.target) == "entry"]
    assert len(entries) == 1 and "raw = data.get('sections')" in ast.unparse(method[0]), (
        "anchor lost: ResearchPanel.apply_state's loop over the sections")
    assert _data_get_keys(entries[0], "entry") == _VIEW_SHAPES["research_section"], (
        "ResearchPanel.apply_state reads other keys of a section than research_section declares")
    on_event = [node for node in tree.body
                if isinstance(node, ast.FunctionDef) and node.name == "_on_event"]
    assert len(on_event) == 1, "anchor lost: _on_event"
    branches = 0
    for node in ast.walk(on_event[0]):
        if not isinstance(node, ast.If):
            continue
        kinds = {cmp.comparators[0].value for cmp in ast.walk(node.test)
                 if isinstance(cmp, ast.Compare) and isinstance(cmp.left, ast.Name)
                 and cmp.left.id == "kind" and isinstance(cmp.comparators[0], ast.Constant)}
        for kind in kinds & set(VAF_LIVE_VIEW_FIELDS):
            branches += 1
            reads[kind] |= _data_get_keys(node.test)
            for stmt in node.body:
                reads[kind] |= _data_get_keys(stmt)
    assert branches >= 2, "anchor lost: the research_state and librarian_state branches"
    assert reads["research_state"] >= {"topic", "stage", "sections", "loop"}
    assert "stage" in reads["librarian_state"]
    for kind, keys in reads.items():
        stray = keys - set(VAF_LIVE_VIEW_FIELDS[kind])
        assert not stray, f"vaf/cli/agent_panels.py reads undeclared {kind} fields {stray}"


def _whole_words(text: str, fields) -> set:
    return {field for field in fields if not re.search(rf"\b{re.escape(field)}\b", text)}


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_the_docs_name_every_declared_field(kind: str) -> None:
    """The protocol doc's payload line and EMBEDDING.md's port row name every field, and the
    row no longer calls the view opaque. MUTATION: delete docTag from the EMBEDDING
    learn_state row - red."""
    fields = VAF_LIVE_VIEW_FIELDS[kind]
    flow = [line for line in FLOW_DOC.read_text(encoding="utf-8").splitlines()
            if line.startswith(f"- `{kind}`")]
    assert len(flow) == 1, f"WEBUI_WEBSOCKET_FLOW.md: {len(flow)} payload lines for {kind}"
    assert not _whole_words(flow[0], fields), (
        f"WEBUI_WEBSOCKET_FLOW.md's {kind} line misses {sorted(_whole_words(flow[0], fields))}")
    rows = [line for line in EMBEDDING_DOC.read_text(encoding="utf-8").splitlines()
            if line.startswith(f"| `{kind}` |")]
    assert len(rows) == 1, f"EMBEDDING.md: {len(rows)} port rows for {kind}"
    assert not _whole_words(rows[0], fields), (
        f"EMBEDDING.md's {kind} row misses {sorted(_whole_words(rows[0], fields))}")
    assert "opaque" not in rows[0]


def _doc_object_keys(text: str, field: str) -> list:
    """The key sets of every `<field>: {...}` and `<field>: [{...}]` in a payload line, the
    outermost keys of each object only (a value may hold objects of its own)."""
    found = []
    for match in re.finditer(rf"\b{re.escape(field)}: \[?\{{", text):
        depth, keys, word = 1, set(), ""
        for char in text[match.end():]:
            depth += (char in "{[") - (char in "}]")
            if depth == 0 or (depth == 1 and char == ","):
                keys.add(word.split(":", 1)[0].strip())
                word = ""
                if depth == 0:
                    break
            else:
                word += char
        found.append(keys)
    return found


@pytest.mark.parametrize("kind", sorted(_VIEW_NESTED))
def test_the_docs_name_every_field_of_a_view_object(kind: str) -> None:
    """The protocol doc's payload line writes each object inside a view with exactly its shape's
    keys. MUTATIONS: put `items` back into `currentFolder.entries` of the librarian_state line -
    red; drop `when` from the coder_state line's commits - red."""
    line = [line for line in FLOW_DOC.read_text(encoding="utf-8").splitlines()
            if line.startswith(f"- `{kind}`")]
    assert len(line) == 1, f"WEBUI_WEBSOCKET_FLOW.md: {len(line)} payload lines for {kind}"
    wanted = [(field, ref.removesuffix("[]")) for field, ref in _VIEW_NESTED[kind].items()]
    wanted += [(field, ref.removesuffix("[]")) for _, shape in list(wanted)
               for field, ref in _VIEW_SHAPE_NESTED.get(shape, {}).items()]
    for field in {field for field, _ in wanted}:
        shapes = sorted(sorted(_VIEW_SHAPES[shape]) for name, shape in wanted if name == field)
        written = sorted(map(sorted, _doc_object_keys(line[0], field)))
        assert written == shapes, (
            f"WEBUI_WEBSOCKET_FLOW.md's {kind} line writes the objects of `{field}` with the "
            f"keys {written}, declared are {shapes}")
