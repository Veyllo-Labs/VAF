# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The declared payload fields of the frames beyond the live views, pinned across every copy.

web/app/page.tsx rebuilds a frame key by key from `data` (typed `any`): a field a producer adds
and the rebuild does not copy is no error anywhere, it is absent. That is how the confirmation
dialog's redaction notes once never reached the dialog. The live views are pinned in
tests/test_live_view_wire_types.py; this file pins the other frames whose producers build
literal payloads:

- the framework's events, `vaf.core.agent_events.VAF_EVENT_FIELDS`: `gate_required` (the sink's
  vocabulary, built by the tool dispatch and the confirmation store), and the port's
  `model_download_progress`, `model_download_done`, `speaker_confirm_pending` and the Workflow
  Runtime panel's `workflow_start`, `workflow_update`, `workflow_output_stream` and
  `workflow_done`;
- the server's own frames, `vaf.harness.ws_protocol.SERVER_OWN_PAYLOAD_FIELDS`:
  `maintenance_progress`, `workflow_run_state` and `workflow_error`.

Every copy is pinned to the declaration: the producers' literals, the page branch's reads (both
ways), the page's maintenance banner type, the registry's union, the web listener's required
fields, the terminal's gate screen and the canonical doc row. The calls a payload reaches the
port through are pinned too: the port's own `publish` and `announce_to_account`, or a wrapper
that passes its `data` on unchanged (`_PASS_THROUGH`), so a wrapper cannot add a key the scan
of its call sites does not see.
"""
import ast
import re
import types
from pathlib import Path

import pytest

from _page_frames import (PAGE, PAGE_EXTRAS, PAGE_UNREAD, ROUTING_KEYS, _trees, frame_producers,
                          page_reads, page_unreadable, producer_callees)
from vaf.core.agent_events import UI_EVENT_TYPES, VAF_EVENT_FIELDS
from vaf.core.progress import VAF_LIVE_VIEW_FIELDS, VAF_LIVE_VIEW_TYPES
from vaf.harness import ws_protocol

ROOT = Path(__file__).resolve().parents[1]
AGENT_BRIDGE = ROOT / "vaf" / "cli" / "tui_app" / "agent_bridge.py"
EMBEDDING_DOC = ROOT / "docs" / "EMBEDDING.md"
OBSERVABILITY_DOC = ROOT / "docs" / "OBSERVABILITY.md"
FLOW_DOC = ROOT / "docs" / "web-ui" / "WEBUI_WEBSOCKET_FLOW.md"
WORKFLOW_UI_DOC = ROOT / "docs" / "web-ui" / "WORKFLOW_UI_COMPONENTS.md"

# Literal, so a mutation of a declaration cannot carry the test with it.
_EVENTS = {
    "gate_required": {"always_trusts_folder", "args_preview", "args_preview_neutralized",
                      "args_preview_redacted", "args_preview_truncated", "command_categories",
                      "cwd", "gate_id", "offer_standing", "reason", "tool"},
    "model_download_progress": {"bytes_done", "bytes_total", "progress_pct", "repo_id",
                                "speed_str"},
    "model_download_done": {"code", "error", "models", "success"},
    "speaker_confirm_pending": {"audioPath", "confirmId", "question", "score"},
    "workflow_start": {"name", "steps", "workflowId"},
    "workflow_update": {"progress", "status", "stepId"},
    "workflow_output_stream": {"line", "workflowId"},
    "workflow_done": {"error", "success", "workflowId"},
}
_SERVER_OWN = {
    "maintenance_progress": {"active", "done", "error", "kind", "pct", "phase", "total"},
    "workflow_run_state": {"state", "workflowId"},
    "workflow_error": {"code", "error"},
}
_DECLARED = {**_EVENTS, **_SERVER_OWN}

# The calls that name a declared type with no payload after them, each with why it builds none.
_NOT_PRODUCERS = frozenset({
    # Announces to the listeners a gate payload the store already holds; the payload is one of
    # the two `gate_required` literals the scan reads (tool_dispatch.py, the store's fallback).
    ("vaf/core/confirmation_store.py", "_notify"),
    # Drops the replay ring's key of a run's output lines when the next run starts; it builds
    # no frame.
    ("vaf/harness/live_view.py", "pop"),
})

# The live views whose payload reaches the port through a call the scan cannot read, a
# `StatePublisher` built for the type or a builder's return value: each is anchored by its
# publisher or builder in tests/test_live_view_wire_types.py (`_PRODUCERS`), which reads the
# keys there. Only for the callee check below; a stale pair fails it.
_VIEW_ANCHORS = {
    "coder_state": {("vaf/tools/coder.py", "StatePublisher")},
    "research_state": {("vaf/tools/research_agent.py", "StatePublisher")},
    "document_state": {("vaf/tools/document_agent.py", "StatePublisher")},
    "librarian_state": {("vaf/tools/librarian.py", "StatePublisher")},
    "learn_state": {("vaf/tools/learn_job.py", "StatePublisher")},
    "browser_state": {("vaf/tools/browser_agent.py", "publish")},
    "subagent_update": {("vaf/tools/coder.py", "StatePublisher")},
}

# The wrappers a producer publishes through: `def <name>(event_type, data)`, which hands `data`
# unchanged to one `publish(None, event_type, data, ...)` and adds only the chat. Their call
# sites are what the producer scan reads, so a key the wrapper added would be invisible.
_PASS_THROUGH = frozenset({
    ("vaf/core/platform.py", "_send_web_update"),
    ("vaf/cli/cmd/workflow.py", "send_web_update"),
    ("vaf/tools/workflow_executor.py", "_push"),
    ("vaf/tools/agent_workflow_builder.py", "_push"),
})
# The port's own entry points a producer may call with the literal, as written at the call,
# and the import the call's first name must be bound to in that file (and by nothing else).
_PORT_CALLS = {
    "publish": ("vaf.core.agent_events", "publish"),
    "announce_to_account": ("vaf.core.agent_events", "announce_to_account"),
    "agent_events.publish": ("vaf.core", "agent_events"),
    "agent_events.announce_to_account": ("vaf.core", "agent_events"),
}
# What to do when a wrapper pin fails, said in every one of its messages.
_WRAPPER_FIX = ("If the wrapper moved or was renamed, adapt its entry in _PASS_THROUGH "
                "(tests/test_frame_payload_fields.py); if it now changes the payload, call "
                "publish with the literal at each call site instead.")


def _declared(kind: str) -> set:
    return set(ws_protocol.PAYLOAD_FIELDS[kind])


def _tree(rel: str) -> ast.Module:
    tree = next((tree for path, tree in _trees() if path.relative_to(ROOT).as_posix() == rel),
                None)
    assert tree is not None, f"anchor lost: {rel} is gone"
    return tree


def _wrong_bindings(tree: ast.AST, name: str, module: str, imported: str) -> list:
    """Every binding of `name` in the module that is not `from <module> import <imported>`
    (an import under another name, a def or class, an assignment, a parameter, an `except ...
    as`), and "no import" when that import is missing. Empty means every use of `name` in the
    file is the import, whatever scope it sits in."""
    wrong, imports = [], 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                bound = alias.asname or alias.name.split(".")[0]
                if bound != name:
                    continue
                if (isinstance(node, ast.ImportFrom) and node.module == module
                        and alias.name == imported and alias.asname is None):
                    imports += 1
                else:
                    wrong.append(f"line {node.lineno}: {ast.unparse(node)}")
        elif (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
              and node.name == name):
            wrong.append(f"line {node.lineno}: def {name}")
        elif isinstance(node, ast.Name) and node.id == name and not isinstance(node.ctx, ast.Load):
            wrong.append(f"line {node.lineno}: {name} bound or deleted")
        elif isinstance(node, ast.arg) and node.arg == name:
            wrong.append(f"line {node.lineno}: parameter {name}")
        elif isinstance(node, ast.ExceptHandler) and node.name == name:
            wrong.append(f"line {node.lineno}: except ... as {name}")
    if not imports:
        wrong.append(f"no `from {module} import {imported}`")
    return wrong


def _site_keys(kind: str, keys: frozenset) -> set:
    """A producer site's keys as the declaration counts them: a server's own frame may carry
    the routing stamp the server writes into it (`sessionId` of `workflow_run_state`), which no
    set holds."""
    return set(keys) - ROUTING_KEYS if kind in _SERVER_OWN else set(keys)


def test_the_declared_event_and_server_fields() -> None:
    """MUTATIONS: add "waited_ms" to maintenance_progress in ws_protocol.py - red; set
    PAYLOAD_FIELDS = dict(...) - red; copy a set with frozenset(VAF_EVENT_FIELDS[k]) in the
    union - red."""
    import vaf

    assert isinstance(VAF_EVENT_FIELDS, types.MappingProxyType)
    assert {kind: set(fields) for kind, fields in VAF_EVENT_FIELDS.items()} == _EVENTS
    assert all(isinstance(fields, frozenset) for fields in VAF_EVENT_FIELDS.values())
    assert set(VAF_EVENT_FIELDS) <= UI_EVENT_TYPES | {"gate_required"}
    assert not set(VAF_EVENT_FIELDS) & VAF_LIVE_VIEW_TYPES
    # Named boundary (agent_events.py, beside UI_EVENT_TYPES): not on the facade.
    assert not hasattr(vaf, "VAF_EVENT_FIELDS")
    assert "VAF_EVENT_FIELDS" not in vaf.__all__

    own = ws_protocol.SERVER_OWN_PAYLOAD_FIELDS
    assert isinstance(own, types.MappingProxyType)
    assert {kind: set(fields) for kind, fields in own.items()} == _SERVER_OWN
    assert all(isinstance(fields, frozenset) for fields in own.values())
    assert set(own) <= ws_protocol.SERVER_OWN_TYPES

    union = ws_protocol.PAYLOAD_FIELDS
    assert isinstance(union, types.MappingProxyType)
    sources = (VAF_LIVE_VIEW_FIELDS, VAF_EVENT_FIELDS, own)
    assert sum(len(source) for source in sources) == len(union), "the three sources overlap"
    assert set(union) == set(VAF_LIVE_VIEW_FIELDS) | set(VAF_EVENT_FIELDS) | set(own)
    for source in sources:
        for kind, fields in source.items():
            assert union[kind] is fields, f"PAYLOAD_FIELDS[{kind!r}] is a copy"
    assert set(union) <= ws_protocol.SERVER_TYPES


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_every_producer_builds_only_declared_fields(kind: str) -> None:
    """Every site under vaf/ that builds the frame is a literal whose keys are declared.
    MUTATIONS: add "eta": 0 to speaker_confirm.py's payload - red; `event["elapsed"] = 1` after
    tool_dispatch.py's gate event - red; publish model_download_progress from a variable - red,
    naming the line; a `**extra` in web_interface.py's maintenance frame - red."""
    sites, _ = frame_producers(kind, _NOT_PRODUCERS)
    declared = _declared(kind)
    beyond = {site: sorted(_site_keys(kind, keys) - declared) for site, keys in sites
              if _site_keys(kind, keys) - declared}
    assert not beyond, (
        f"{kind}: producers build beyond the declaration: {beyond}. Declare the field "
        "(vaf/core/agent_events.py VAF_EVENT_FIELDS, or vaf/harness/ws_protocol.py "
        "SERVER_OWN_PAYLOAD_FIELDS) and forward it in web/app/page.tsx in the same change.")


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_the_producers_cover_the_declaration(kind: str) -> None:
    """A declared field no producer builds is a promise the declaration should not make.
    MUTATION: remove "cwd" from tool_dispatch.py's gate event - red."""
    sites, _ = frame_producers(kind, _NOT_PRODUCERS)
    assert sites, f"anchor lost: no producer of {kind} under vaf/"
    built = set().union(*(_site_keys(kind, keys) for _, keys in sites))
    assert built == _declared(kind), (
        f"{kind}: declared but built by no producer: {sorted(_declared(kind) - built)}. Remove "
        "the field from the declaration (a removal is a /ws break: CHANGELOG line, and the page "
        "stops reading it), or build it in a producer")


def test_the_non_producers_are_still_there() -> None:
    """A listed non-producer that no longer exists is a stale allowance.
    MUTATION: add an unused ("vaf/x.py", "f") to _NOT_PRODUCERS - red."""
    excused = set().union(*(frame_producers(kind, _NOT_PRODUCERS)[1] for kind in _DECLARED))
    assert excused == set(_NOT_PRODUCERS), (
        f"_NOT_PRODUCERS lists {sorted(set(_NOT_PRODUCERS) - excused)}, which no longer names "
        "a frame of a declared type; remove the entry from _NOT_PRODUCERS")


def test_no_declared_set_holds_a_routing_key() -> None:
    """The routing stamps are the web interface's and the server's, never a payload field.
    MUTATION: add "sessionId" to workflow_run_state in ws_protocol.py - red."""
    stamped = {kind: sorted(fields & ROUTING_KEYS)
               for kind, fields in ws_protocol.PAYLOAD_FIELDS.items() if fields & ROUTING_KEYS}
    assert not stamped, (
        f"declared payload fields hold routing keys: {stamped}. The stamp is added by the web "
        "interface or the server (tests/_page_frames.py ROUTING_KEYS); remove it from the set")


@pytest.mark.parametrize("kind", sorted(ws_protocol.PAYLOAD_FIELDS))
def test_the_producers_call_the_port_or_a_pass_through(kind: str) -> None:
    """A literal reaches the port through `publish` or `announce_to_account` of
    vaf.core.agent_events (called bare or as `agent_events.<name>`, the name bound only by that
    import in the file) or a pinned pass-through wrapper: any other callee could add or drop
    keys after the scan read them. The callee is compared as written, so `other.publish(...)`
    is not the port. MUTATIONS: route one workflow_update site through a new local helper
    `_send2` - red; call `_bus.publish(None, "subagent_update", {...})` in
    vaf/cli/cmd/subagent.py - red; bind `publish` to another module's in research_agent.py -
    red."""
    anchors = _VIEW_ANCHORS.get(kind, set())
    callees = producer_callees(kind, _NOT_PRODUCERS | anchors)
    other = sorted(pair for pair in callees
                   if pair[1] not in _PORT_CALLS and pair not in _PASS_THROUGH)
    assert not other, (
        f"{kind} is published through {other}, which is neither the port's publish nor a "
        "pinned pass-through wrapper; call publish (vaf.core.agent_events) with the literal, "
        "or make the helper `def <name>(event_type, data)` that hands data unchanged to "
        "publish and add it to _PASS_THROUGH in tests/test_frame_payload_fields.py")
    for rel, callee in sorted(callees):
        if callee not in _PORT_CALLS:
            continue
        head = callee.split(".")[0]
        wrong = _wrong_bindings(_tree(rel), head, *_PORT_CALLS[callee])
        assert not wrong, (
            f"{rel} publishes {kind} through {callee}, but {head} there is not only the port's "
            f"import: {wrong}; import it as `from {_PORT_CALLS[callee][0]} import "
            f"{_PORT_CALLS[callee][1]}` and bind the name to nothing else in that file")
    _, excused = frame_producers(kind, _NOT_PRODUCERS | anchors)
    assert anchors <= excused, (
        f"{kind}: _VIEW_ANCHORS lists {sorted(anchors - excused)}, which names no {kind} "
        "publisher any more; remove or correct the entry")


def _names(func: ast.AST, name: str) -> list:
    return [node for node in ast.walk(func) if isinstance(node, ast.Name) and node.id == name]


@pytest.mark.parametrize("rel,name", sorted(_PASS_THROUGH))
def test_the_pass_through_wrappers_add_nothing(rel: str, name: str) -> None:
    """Each wrapper is a plain `def <name>(event_type, data)` (no decorator) that hands `data`
    unchanged to one `publish(None, event_type, data, ...)`, `publish` being the file's import
    from vaf.core.agent_events and `event_type` and `data` never rebound; it is called only
    with a literal type and never handed on. MUTATIONS: `data["x"] = 1` inside
    workflow_executor.py's `_push` - red; `publish(None, event_type, dict(data, x=1))` in
    cli/cmd/workflow.py's wrapper - red; `_push(kind_name, {...})` with a variable type in
    agent_workflow_builder.py - red; a decorator on `_push` - red; a local `def publish` inside
    the wrapper - red; `event_type = "workflow_done"` before its publish - red."""
    tree = _tree(rel)
    defs = [node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    assert len(defs) == 1, (
        f"anchor lost: {rel} has {len(defs)} functions named {name}. {_WRAPPER_FIX}")
    func = defs[0]
    params = [arg.arg for arg in func.args.posonlyargs + func.args.args]
    assert params == ["event_type", "data"] and not (
        func.args.vararg or func.args.kwarg or func.args.kwonlyargs), (
        f"anchor lost: {rel} {name} is not `def {name}(event_type, data)`. {_WRAPPER_FIX}")
    assert not func.decorator_list, (
        f"{rel} {name} is decorated ({[ast.unparse(d) for d in func.decorator_list]}); a "
        f"decorator can change the payload where the scan does not look. {_WRAPPER_FIX}")
    rebound = [f"line {node.lineno}: {ast.unparse(node)}" for node in ast.walk(func)
               if (isinstance(node, ast.Name) and node.id in ("event_type", "data")
                   and not isinstance(node.ctx, ast.Load))
               or (isinstance(node, ast.arg) and node.arg in ("event_type", "data")
                   and node not in func.args.args + func.args.posonlyargs)]
    assert not rebound, (
        f"{rel} {name} rebinds event_type or data ({rebound}); the frame it publishes is then "
        f"not the one its call site names. {_WRAPPER_FIX}")
    wrong = _wrong_bindings(tree, "publish", "vaf.core.agent_events", "publish")
    assert not wrong, (
        f"{rel}: publish is not only the port's import ({wrong}), so {name} may hand data to "
        f"another function. Import it as `from vaf.core.agent_events import publish` and bind "
        f"the name to nothing else in that file. {_WRAPPER_FIX}")
    publishes, bad = [], []
    for node in _names(func, "data"):
        parent = next((up for up in ast.walk(func) if node in ast.iter_child_nodes(up)), None)
        if (isinstance(node.ctx, ast.Load) and isinstance(parent, ast.Call)
                and isinstance(parent.func, ast.Name) and parent.func.id == "publish"
                and len(parent.args) >= 3
                and parent.args[2] is node and isinstance(parent.args[0], ast.Constant)
                and parent.args[0].value is None and isinstance(parent.args[1], ast.Name)
                and parent.args[1].id == "event_type"):
            publishes.append(parent)
        else:
            bad.append(f"line {node.lineno}: {ast.unparse(parent) if parent else 'data'}")
    assert not bad, (f"{rel} {name} uses data beyond handing it to publish: {bad}; a key it "
                     f"adds or drops there is one the scan of its call sites does not see. "
                     f"{_WRAPPER_FIX}")
    assert len(publishes) == 1, (
        f"{rel} {name} hands data to publish {len(publishes)} times, expected exactly once. "
        f"{_WRAPPER_FIX}")
    calls = [node for node in ast.walk(tree)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
             and node.func.id == name]
    assert calls, f"anchor lost: {rel} never calls {name}. {_WRAPPER_FIX}"
    variable = [f"line {call.lineno}: {ast.unparse(call)[:80]}" for call in calls
                if not (call.args and isinstance(call.args[0], ast.Constant)
                        and isinstance(call.args[0].value, str))]
    assert not variable, (
        f"{rel} calls {name} with a type that is no string literal: {variable}; the scan "
        f"recognises a frame only by its literal type, so pass the type as a string literal at "
        f"the call. {_WRAPPER_FIX}")
    called = {id(call.func) for call in calls}
    handed = [f"line {node.lineno}" for node in _names(tree, name) if id(node) not in called]
    assert not handed, (f"{rel} hands {name} on or rebinds it without calling it ({handed}); a "
                        f"call through the alias is one the scan does not see, so call {name} "
                        f"by its name. {_WRAPPER_FIX}")



@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_the_page_reads_every_declared_field(kind: str) -> None:
    """MUTATION: delete the `args_preview_redacted:` line of the gate branch - red."""
    missing = _declared(kind) - PAGE_UNREAD.get(kind, frozenset()) - page_reads(kind)
    assert not missing, (
        f"web/app/page.tsx's {kind} branch does not read {sorted(missing)}: the field-by-field "
        "rebuild drops them. Read each one in the branch, or, when the page deliberately does "
        "not show it, list it with the reason in PAGE_UNREAD (tests/_page_frames.py)")


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_the_page_reads_only_declared_fields(kind: str) -> None:
    """MUTATION: read data.waited in the maintenance branch - red."""
    unreadable = page_unreadable(kind)
    assert not unreadable, (
        f"web/app/page.tsx's {kind} branch reads the frame in a way whose field cannot be "
        f"named ({unreadable}); read each field by name, and do not alias the frame")
    stray = page_reads(kind) - _declared(kind) - PAGE_EXTRAS
    assert not stray, (
        f"web/app/page.tsx's {kind} branch reads {sorted(stray)}, which no producer sends; "
        "declare it (VAF_EVENT_FIELDS in vaf/core/agent_events.py, or SERVER_OWN_PAYLOAD_FIELDS "
        "in vaf/harness/ws_protocol.py) and build it, or drop the read")


def test_the_page_unread_allowances_are_live() -> None:
    """Every allowance names a declared field its branch really does not read.
    MUTATION: add "score" to PAGE_UNREAD for speaker_confirm_pending - red."""
    for kind, fields in PAGE_UNREAD.items():
        assert fields <= _declared(kind), (
            f"{kind}: PAGE_UNREAD allows {sorted(fields - _declared(kind))}, which is not "
            "declared; remove it from PAGE_UNREAD (tests/_page_frames.py)")
        read = fields & page_reads(kind)
        assert not read, (
            f"{kind}: the page reads {sorted(read)}, so the allowance is stale; remove it from "
            "PAGE_UNREAD (tests/_page_frames.py)")


def test_the_maintenance_banner_is_a_declared_view() -> None:
    """The banner's state type is written against the declaration, so `npm run build` fails
    when the handler drops a field. MUTATION: turn MaintenanceStatus back into a plain object
    type - red."""
    page = PAGE.read_text(encoding="utf-8")
    assert page.count("type MaintenanceStatus = DeclaredView<'maintenance_progress', {") == 1
    assert "useState<MaintenanceStatus | null>(null)" in page
    assert "const next: MaintenanceStatus = {" in page
    assert not re.search(r"setMaintenanceStatus\]\s*=\s*useState<\{", page), (
        "the maintenance banner keeps an inline state type beside the declared one")


def test_the_required_fields_are_declared() -> None:
    """The web listener sends a frame only when its required field survived the masking; for a
    declared type that field must be one the producers build. MUTATION: change
    _REQUIRED_FIELD's browser_frame_update to "image" - red."""
    from vaf.harness.web_interface import _REQUIRED_FIELD

    checked = {kind: field for kind, field in _REQUIRED_FIELD.items()
               if kind in ws_protocol.PAYLOAD_FIELDS}
    assert set(checked) == {"speaker_confirm_pending", "browser_frame_update",
                            "browser_step_update", "workflow_start", "workflow_update",
                            "workflow_output_stream", "workflow_done"}, sorted(checked)
    wrong = {kind: field for kind, field in checked.items()
             if field not in ws_protocol.PAYLOAD_FIELDS[kind]}
    assert not wrong, (
        f"_REQUIRED_FIELD (vaf/harness/web_interface.py) names undeclared fields: {wrong}; name "
        "a field the type's producers build, or declare and build the field")


def _gate_reads() -> set:
    """The keys `show_gate_event` reads from its event, `<evt>.get("k")` and `<evt>["k"]`, the
    event being its second parameter. Anchored on the function's name, not on a line."""
    tree = ast.parse(AGENT_BRIDGE.read_text(encoding="utf-8"))
    found = [node for node in ast.walk(tree)
             if isinstance(node, ast.FunctionDef) and node.name == "show_gate_event"]
    assert len(found) == 1, "anchor lost: vaf/cli/tui_app/agent_bridge.py show_gate_event"
    func = found[0]
    assert len(func.args.args) >= 2, "anchor lost: show_gate_event(events, evt)"
    evt = func.args.args[1].arg
    reads = set()
    for node in ast.walk(func):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get" and isinstance(node.func.value, ast.Name)
                and node.func.value.id == evt and node.args
                and isinstance(node.args[0], ast.Constant)):
            reads.add(node.args[0].value)
        elif (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
              and node.value.id == evt):
            assert isinstance(node.slice, ast.Constant), (
                f"show_gate_event reads a computed key at line {node.lineno}")
            reads.add(node.slice.value)
    return reads


def test_the_terminal_gate_reads_declared_fields() -> None:
    """The terminal's gate screen (both bridges call it) reads the gate's event itself, so a
    renamed field would blank its notes. MUTATION: make it read evt.get("preview") - red."""
    reads = _gate_reads()
    stray = reads - _declared("gate_required")
    assert not stray, (
        f"vaf/cli/tui_app/agent_bridge.py show_gate_event reads {sorted(stray)}, which no "
        "gate_required producer sends; declare and build the field (VAF_EVENT_FIELDS in "
        "vaf/core/agent_events.py) or stop reading it")
    assert {"gate_id", "tool", "reason", "args_preview"} <= reads, "anchor lost: the gate reads"


# The canonical doc of each declared type: the file and the start of its one row or line.
_DOC_ROWS = {
    "gate_required": (OBSERVABILITY_DOC, "| `gate_required` |"),
    "model_download_progress": (EMBEDDING_DOC, "| `model_download_progress` |"),
    "model_download_done": (EMBEDDING_DOC, "| `model_download_done` |"),
    "speaker_confirm_pending": (EMBEDDING_DOC, "| `speaker_confirm_pending` |"),
    "workflow_start": (EMBEDDING_DOC, "| `workflow_start` |"),
    "workflow_update": (EMBEDDING_DOC, "| `workflow_update` |"),
    "workflow_output_stream": (EMBEDDING_DOC, "| `workflow_output_stream` |"),
    "workflow_done": (EMBEDDING_DOC, "| `workflow_done` |"),
    "maintenance_progress": (FLOW_DOC, "- `maintenance_progress`:"),
    "workflow_run_state": (FLOW_DOC, "- `workflow_run_state`:"),
    "workflow_error": (FLOW_DOC, "- `workflow_error`:"),
}


def test_every_declared_type_has_a_doc_row() -> None:
    assert set(_DOC_ROWS) == set(_DECLARED)


# The other docs that give a declared type's payload in a table row of their own; the row's
# payload cell (its second) names every field too.
_MIRROR_ROWS = {
    "workflow_error": (WORKFLOW_UI_DOC, "| `workflow_error` |"),
}


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_the_docs_name_every_declared_field(kind: str) -> None:
    """MUTATION: delete `score` from EMBEDDING.md's speaker_confirm_pending row - red."""
    _row_names_every_field(kind, *_DOC_ROWS[kind])


@pytest.mark.parametrize("kind", sorted(_MIRROR_ROWS))
def test_the_mirror_rows_name_every_declared_field(kind: str) -> None:
    """MUTATION: put WORKFLOW_UI_COMPONENTS.md's workflow_error payload back to `{error}` -
    red."""
    _row_names_every_field(kind, *_MIRROR_ROWS[kind], cell=2)


def _row_names_every_field(kind: str, doc: Path, head: str, cell=None) -> None:
    """The doc's one line starting `head` (or, with `cell`, that cell of the table row) names
    every declared field of `kind` as a whole word."""
    rows = [line for line in doc.read_text(encoding="utf-8").splitlines()
            if line.startswith(head)]
    rel = doc.relative_to(ROOT).as_posix()
    assert len(rows) == 1, f"{rel}: {len(rows)} rows starting {head!r}, expected exactly one"
    text = rows[0] if cell is None else rows[0].split("|")[cell]
    missing = sorted(field for field in _declared(kind)
                     if not re.search(rf"\b{re.escape(field)}\b", text))
    assert not missing, (
        f"{rel}'s {kind} row misses {missing}; add each field to that row with what it "
        "carries")


def test_embedding_says_which_frames_are_declared() -> None:
    """The port table's closing paragraph names the declared views and events, and the one view
    left undeclared; the interactive browser's row names every field it sends.
    MUTATION: restore "Three other events" - red."""
    text = EMBEDDING_DOC.read_text(encoding="utf-8")
    fix = ("; docs/EMBEDDING.md's paragraph after the port table must name the declared views "
           "and the declared events (vaf.core.agent_events.VAF_EVENT_FIELDS)")
    for stale in ("For six of them", "the other four views", "For eight of them",
                  "The other two views", "Three other events"):
        assert stale not in text, f"stale count {stale!r}" + fix
    assert "vaf.core.agent_events.VAF_EVENT_FIELDS" in text, "no VAF_EVENT_FIELDS" + fix
    head = "The ten live views (`vaf.core.progress.VAF_LIVE_VIEW_TYPES`)"
    assert text.count(head) == 1, "anchor lost: the paragraph after the port table" + fix
    paragraph = text[text.index(head):].split("\n\n", 1)[0]
    assert "For nine of them" in paragraph, "the paragraph does not say nine views" + fix
    assert "`browser_interactive_state`" in paragraph, (
        "the paragraph does not name the one undeclared view" + fix)
    assert "Eight other events" in text, "the declared events are not counted as eight" + fix
    rows = [line for line in text.splitlines()
            if line.startswith("| `browser_interactive_state` |")]
    assert len(rows) == 1 and re.search(r"\bresumable\b", rows[0]), (
        f"{rows}: docs/EMBEDDING.md needs one browser_interactive_state row that names "
        "`resumable` (vaf/core/browser_interactive.py sends it)")
