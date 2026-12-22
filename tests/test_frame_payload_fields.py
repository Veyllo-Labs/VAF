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
  vocabulary, built by the tool dispatch and the confirmation store), `model_download_progress`
  and `speaker_confirm_pending` (the port's);
- the server's own frames, `vaf.harness.ws_protocol.SERVER_OWN_PAYLOAD_FIELDS`:
  `maintenance_progress`.

Every copy is pinned to the declaration: the producers' literals, the page branch's reads (both
ways), the page's maintenance banner type, the registry's union, the web listener's required
fields, the terminal's gate screen and the canonical doc row.
"""
import ast
import re
import types
from pathlib import Path

import pytest

from _page_frames import (PAGE, PAGE_EXTRAS, PAGE_UNREAD, frame_producers, page_reads,
                          page_unreadable)
from vaf.core.agent_events import UI_EVENT_TYPES, VAF_EVENT_FIELDS
from vaf.core.progress import VAF_LIVE_VIEW_FIELDS, VAF_LIVE_VIEW_TYPES
from vaf.harness import ws_protocol

ROOT = Path(__file__).resolve().parents[1]
AGENT_BRIDGE = ROOT / "vaf" / "cli" / "tui_app" / "agent_bridge.py"
EMBEDDING_DOC = ROOT / "docs" / "EMBEDDING.md"
OBSERVABILITY_DOC = ROOT / "docs" / "OBSERVABILITY.md"
FLOW_DOC = ROOT / "docs" / "web-ui" / "WEBUI_WEBSOCKET_FLOW.md"

# Literal, so a mutation of a declaration cannot carry the test with it.
_EVENTS = {
    "gate_required": {"always_trusts_folder", "args_preview", "args_preview_neutralized",
                      "args_preview_redacted", "args_preview_truncated", "command_categories",
                      "cwd", "gate_id", "offer_standing", "reason", "tool"},
    "model_download_progress": {"bytes_done", "bytes_total", "progress_pct", "repo_id",
                                "speed_str"},
    "speaker_confirm_pending": {"audioPath", "confirmId", "question", "score"},
}
_SERVER_OWN = {
    "maintenance_progress": {"active", "done", "error", "kind", "pct", "phase", "total"},
}
_DECLARED = {**_EVENTS, **_SERVER_OWN}

# The calls that name a declared type with no payload after them, each with why it builds none.
_NOT_PRODUCERS = frozenset({
    # Announces to the listeners a gate payload the store already holds; the payload is one of
    # the two `gate_required` literals the scan reads (tool_dispatch.py, the store's fallback).
    ("vaf/core/confirmation_store.py", "_notify"),
})


def _declared(kind: str) -> set:
    return set(ws_protocol.PAYLOAD_FIELDS[kind])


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
    beyond = {site: sorted(keys - declared) for site, keys in sites if keys - declared}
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
    built = set().union(*(keys for _, keys in sites))
    assert built == _declared(kind), (
        f"{kind}: declared but built by no producer: {sorted(_declared(kind) - built)}. Remove "
        "the field from the declaration (a removal is a /ws break: CHANGELOG line, and the page "
        "stops reading it), or build it in a producer")


def test_the_non_producers_are_still_there() -> None:
    """A listed non-producer that no longer exists is a stale allowance."""
    _, excused = frame_producers("gate_required", _NOT_PRODUCERS)
    assert excused == set(_NOT_PRODUCERS), (
        f"_NOT_PRODUCERS lists {sorted(set(_NOT_PRODUCERS) - excused)}, which no longer names "
        "a gate_required frame; remove the entry from _NOT_PRODUCERS")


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
                            "browser_step_update"}, sorted(checked)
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
    "speaker_confirm_pending": (EMBEDDING_DOC, "| `speaker_confirm_pending` |"),
    "maintenance_progress": (FLOW_DOC, "- `maintenance_progress`:"),
}


def test_every_declared_type_has_a_doc_row() -> None:
    assert set(_DOC_ROWS) == set(_DECLARED)


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_the_docs_name_every_declared_field(kind: str) -> None:
    """MUTATION: delete `score` from EMBEDDING.md's speaker_confirm_pending row - red."""
    doc, head = _DOC_ROWS[kind]
    rows = [line for line in doc.read_text(encoding="utf-8").splitlines()
            if line.startswith(head)]
    rel = doc.relative_to(ROOT).as_posix()
    assert len(rows) == 1, f"{rel}: {len(rows)} rows starting {head!r}, expected exactly one"
    missing = sorted(field for field in _declared(kind)
                     if not re.search(rf"\b{re.escape(field)}\b", rows[0]))
    assert not missing, (
        f"{rel}'s {kind} row misses {missing}; add each field to that row with what it "
        "carries")


def test_embedding_says_which_frames_are_declared() -> None:
    """The port table's closing paragraph names the declared views and events; the
    interactive browser's row names every field it sends."""
    text = EMBEDDING_DOC.read_text(encoding="utf-8")
    fix = ("; docs/EMBEDDING.md's paragraph after the port table must name the declared views "
           "and the declared events (vaf.core.agent_events.VAF_EVENT_FIELDS)")
    assert "For six of them" not in text and "the other four views" not in text, "stale count" + fix
    assert "vaf.core.agent_events.VAF_EVENT_FIELDS" in text, "no VAF_EVENT_FIELDS" + fix
    rows = [line for line in text.splitlines()
            if line.startswith("| `browser_interactive_state` |")]
    assert len(rows) == 1 and re.search(r"\bresumable\b", rows[0]), (
        f"{rows}: docs/EMBEDDING.md needs one browser_interactive_state row that names "
        "`resumable` (vaf/core/browser_interactive.py sends it)")
