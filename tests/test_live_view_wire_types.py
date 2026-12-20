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

THE FIELDS, ONE LEVEL DOWN. For the six views the page rebuilds into a state object
(`coder_state`, `research_state`, `document_state`, `librarian_state`, `browser_state`,
`learn_state`) the field list is declared too, `VAF_LIVE_VIEW_FIELDS`, and the second half
of this file pins every copy of it: the producers' literal payloads, the page branch's
`data.<field>` reads, the page's DeclaredView state types, the terminal panels' reads, the
bridge model's typed overlap and the two docs.
"""
import ast
import functools
import re
from pathlib import Path

import pytest

from vaf.core.progress import VAF_LIVE_VIEW_FIELDS, VAF_LIVE_VIEW_TYPES

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "web" / "app" / "page.tsx"
INTERFACE = ROOT / "vaf" / "harness" / "web_interface.py"


@functools.lru_cache(maxsize=1)
def _trees() -> tuple:
    """Every module under vaf/, parsed once for the scans below."""
    return tuple((path, ast.parse(path.read_text(encoding="utf-8")))
                 for path in sorted((ROOT / "vaf").rglob("*.py")))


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


# ── the declared payload fields of the six state views ──────────────────────
#
# `VAF_LIVE_VIEW_FIELDS` is the field list of the six views the page rebuilds into a state
# object key by key. Every copy of that list is pinned to it below: the producers (by their
# literal payload), the page's rebuild (by its `data.<field>` reads), the page's state types
# (DeclaredView, checked by the TypeScript build and by tests/test_live_view_fields_web.py),
# the terminal panels' reads and the two docs. The generated TypeScript and the snapshot are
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
    "learn_state": {"batch", "batchesTotal", "docName", "docTag", "phase"},
}
# What a page branch may read beside the declared fields: the routing stamps of the web
# interface and the page's own marker for a replayed frame.
_PAGE_EXTRAS = {"sessionId", "roomId", "replay"}
# The state view of each declared type in SubAgentWindow.tsx; learn_state lives in the page.
_WINDOW_TYPES = {"coder_state": "CoderViewState", "research_state": "ResearchViewState",
                 "document_state": "DocumentViewState", "librarian_state": "LibrarianViewState",
                 "browser_state": "BrowserViewState"}


def test_the_declared_fields_are_the_six_views() -> None:
    """MUTATION: add "elapsed" to coder_state in vaf/core/progress.py - red."""
    import types

    import vaf

    from vaf.core import progress

    assert "VAF_LIVE_VIEW_FIELDS" in progress.__all__
    assert isinstance(VAF_LIVE_VIEW_FIELDS, types.MappingProxyType)
    assert {kind: set(fields) for kind, fields in VAF_LIVE_VIEW_FIELDS.items()} == _DECLARED
    assert all(isinstance(fields, frozenset) for fields in VAF_LIVE_VIEW_FIELDS.values())
    assert set(VAF_LIVE_VIEW_FIELDS) <= VAF_LIVE_VIEW_TYPES
    assert sum(len(fields) for fields in VAF_LIVE_VIEW_FIELDS.values()) == 54
    # Named boundary (progress.py docstring): not on the facade.
    assert not hasattr(vaf, "VAF_LIVE_VIEW_FIELDS")
    assert "VAF_LIVE_VIEW_FIELDS" not in vaf.__all__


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


def _subscript_keys(func: ast.AST, base: str, *, stores_only: bool) -> set:
    """The literal keys of `<base>["k"]` in `func` (stored ones only, or every one)."""
    keys = set()
    for node in ast.walk(func):
        if (isinstance(node, ast.Subscript) and ast.unparse(node.value) == base
                and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str)
                and (not stores_only or isinstance(node.ctx, ast.Store))):
            keys.add(node.slice.value)
    return keys


def _coder_keys() -> set:
    anchor = "vaf/tools/coder.py _emit_coder_state payload"
    func = _function(_tree_of("vaf/tools/coder.py"), "_emit_coder_state", anchor)
    return _keys(_assigned_dict(func, "payload", anchor), anchor)


def _research_keys() -> set:
    anchor = "vaf/tools/research_agent.py _emit_research_state payload"
    func = _function(_tree_of("vaf/tools/research_agent.py"), "_emit_research_state", anchor)
    return _keys(_assigned_dict(func, "payload", anchor), anchor)


def _document_keys() -> set:
    anchor = "vaf/tools/document_agent.py self._doc_state = {...}"
    tree = _tree_of("vaf/tools/document_agent.py")
    keys = _keys(_assigned_dict(tree, "self._doc_state", anchor), anchor)
    # Every later write, `self._doc_state["k"] = ...` or `.update({...})`, must stay inside
    # the declared set too: the publisher sends the whole dict.
    later = _subscript_keys(tree, "self._doc_state", stores_only=False)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and ast.unparse(node.func) == "self._doc_state.update"
                and node.args and isinstance(node.args[0], ast.Dict)):
            later |= _keys(node.args[0], anchor)
    extra = later - keys
    assert not extra, f"{anchor}: keys written later that the literal does not hold: {extra}"
    return keys


def _librarian_keys() -> set:
    anchor = "vaf/tools/librarian.py _build_librarian_state return {...}"
    tree = _tree_of("vaf/tools/librarian.py")
    func = _function(tree, "_build_librarian_state", anchor)
    returned = [node.value for node in ast.walk(func)
                if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict)]
    assert len(returned) == 1, f"anchor lost: {anchor} ({len(returned)} returned dicts)"
    emit_anchor = "vaf/tools/librarian.py _emit_librarian_state state[...]"
    emit = _function(tree, "_emit_librarian_state", emit_anchor)
    stamped = _subscript_keys(emit, "state", stores_only=True)
    assert stamped, f"anchor lost: {emit_anchor}"
    return _keys(returned[0], anchor) | stamped


def _browser_keys() -> set:
    anchor = "vaf/tools/browser_agent.py _build_browser_state return {...}"
    func = _function(_tree_of("vaf/tools/browser_agent.py"), "_build_browser_state", anchor)
    returned = [node.value for node in ast.walk(func)
                if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict)]
    assert len(returned) == 1, f"anchor lost: {anchor} ({len(returned)} returned dicts)"
    return _keys(returned[0], anchor)


def _learn_keys() -> set:
    anchor = "vaf/tools/learn_job.py run_learn_job publisher.publish({...})"
    func = _function(_tree_of("vaf/tools/learn_job.py"), "run_learn_job", anchor)
    frames = [_keys(node.args[0], anchor) for node in ast.walk(func)
              if isinstance(node, ast.Call) and ast.unparse(node.func) == "publisher.publish"
              and node.args and isinstance(node.args[0], ast.Dict)]
    assert frames, f"anchor lost: {anchor}"
    union = set().union(*frames)
    declared = set(VAF_LIVE_VIEW_FIELDS["learn_state"])
    for frame in frames:
        assert frame <= declared, f"{anchor}: a frame sends undeclared keys {frame - declared}"
    return union


# The producer of each declared view: the file its producer sites must be in, and the
# function that reads the keys it builds.
_PRODUCERS = {
    "coder_state": ("vaf/tools/coder.py", _coder_keys),
    "research_state": ("vaf/tools/research_agent.py", _research_keys),
    "document_state": ("vaf/tools/document_agent.py", _document_keys),
    "librarian_state": ("vaf/tools/librarian.py", _librarian_keys),
    "browser_state": ("vaf/tools/browser_agent.py", _browser_keys),
    "learn_state": ("vaf/tools/learn_job.py", _learn_keys),
}


def test_every_declared_view_has_a_producer_anchor() -> None:
    assert set(_PRODUCERS) == set(VAF_LIVE_VIEW_FIELDS)


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_every_producer_builds_exactly_the_declared_fields(kind: str) -> None:
    """The keys the producer literally builds are the declared set, no more, no fewer.
    MUTATIONS: add "elapsed": 0 to coder.py's payload - red; delete "loop" from
    research_agent.py's payload - red; rename _build_browser_state - red, "anchor lost"."""
    built = _PRODUCERS[kind][1]()
    declared = set(VAF_LIVE_VIEW_FIELDS[kind])
    assert built == declared, (
        f"{kind}: the producer builds {sorted(built - declared)} beyond the declaration and "
        f"misses {sorted(declared - built)}. Change VAF_LIVE_VIEW_FIELDS in vaf/core/progress.py "
        "and forward the field in web/app/page.tsx in the same change.")


def test_every_producer_site_of_a_declared_view_is_anchored() -> None:
    """A second producer of a declared view would send fields no anchor reads.
    MUTATION: add StatePublisher("research_state") to another module under vaf/tools - red."""
    produced = _produced_types()
    for kind, (rel, _) in sorted(_PRODUCERS.items()):
        sites = produced.get(kind, [])
        assert sites, f"{kind}: no producer site found"
        stray = [site for site in sites if site.rsplit(":", 1)[0] != rel]
        assert not stray, (
            f"{kind} is produced at {stray}, outside its anchored producer {rel}; the field "
            "guard reads only the anchor, so extend _PRODUCERS for the new site")


def _page_branch(src: str, kind: str) -> str:
    """The text of page.tsx's `data.type === '<kind>'` branch, up to the next one."""
    head = f"data.type === '{kind}'"
    count = src.count(head)
    if count != 1:
        raise AssertionError(f"page.tsx has {count} `{head}` branches, expected exactly one")
    start = src.index(head) + len(head)
    end = src.find("data.type ===", start)
    return src[start:end if end != -1 else len(src)]


def _page_reads(kind: str) -> set:
    return set(re.findall(r"\bdata\.([A-Za-z_$][\w$]*)",
                          _page_branch(PAGE.read_text(encoding="utf-8"), kind)))


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_the_page_forwards_every_declared_field(kind: str) -> None:
    """MUTATIONS: delete the `phases:` line of the coder_state branch - red; add "elapsed" to
    the declaration and to coder.py's payload but not to the page - red."""
    missing = set(VAF_LIVE_VIEW_FIELDS[kind]) - _page_reads(kind)
    assert not missing, (
        f"web/app/page.tsx's {kind} branch does not read {sorted(missing)}: the field-by-field "
        "rebuild drops them, and the window never sees them")


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_the_page_reads_only_declared_fields(kind: str) -> None:
    """MUTATION: add data.elapsedMs to the research_state branch - red."""
    stray = _page_reads(kind) - set(VAF_LIVE_VIEW_FIELDS[kind]) - _PAGE_EXTRAS
    assert not stray, (
        f"web/app/page.tsx's {kind} branch reads {sorted(stray)}, which the producer never "
        "sends; declare it in VAF_LIVE_VIEW_FIELDS (and build it) or drop the read")


def test_the_state_types_are_declared_views() -> None:
    """The window's five state types and the page's learn state are DeclaredView, and the
    page keeps no inline copy of them. MUTATION: turn CoderViewState back into a plain object
    type - red."""
    window = SUBAGENT_WINDOW.read_text(encoding="utf-8")
    for kind, name in _WINDOW_TYPES.items():
        assert f"export type {name} = DeclaredView<'{kind}', {{" in window, name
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
    (vaf/core/progress.py, "WHAT LOOKS LIKE A FREE FIELD IS A LOADED GUN"). The one overlap
    today, `browser_state.status`, is a string on both sides. MUTATION: add
    `step: Optional[str] = None` to SubAgentStreamUpdate - red."""
    from vaf.harness.web_server import SubAgentStreamUpdate

    typed = set(SubAgentStreamUpdate.model_fields) - {"type"}
    overlap = {(kind, field) for kind, fields in VAF_LIVE_VIEW_FIELDS.items()
               for field in fields if field in typed}
    assert overlap == {("browser_state", "status")}, (
        f"declared live-view fields that SubAgentStreamUpdate also types: {sorted(overlap)}. "
        "Read the progress.py docstring on the bridge's typed fields before adding one: a "
        "value of another type there drops every event of the run on the bridge lane.")


def _data_get_keys(node: ast.AST) -> set:
    keys = set()
    for call in ast.walk(node):
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr == "get" and isinstance(call.func.value, ast.Name)
                and call.func.value.id == "data" and call.args
                and isinstance(call.args[0], ast.Constant)):
            keys.add(call.args[0].value)
    return keys


def test_the_terminal_panels_read_declared_fields() -> None:
    """The terminal's research and librarian panels paint from the frame itself, so a renamed
    field would leave them blank. MUTATION: make ResearchPanel.apply_state read
    data.get("title") - red."""
    tree = ast.parse(AGENT_PANELS.read_text(encoding="utf-8"))
    reads = {kind: set() for kind in VAF_LIVE_VIEW_FIELDS}
    apply_state = [node for node in ast.walk(tree)
                   if isinstance(node, ast.ClassDef) and node.name == "ResearchPanel"]
    assert len(apply_state) == 1, "anchor lost: ResearchPanel"
    method = [node for node in apply_state[0].body
              if isinstance(node, ast.FunctionDef) and node.name == "apply_state"]
    assert len(method) == 1, "anchor lost: ResearchPanel.apply_state"
    reads["research_state"] |= _data_get_keys(method[0])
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
