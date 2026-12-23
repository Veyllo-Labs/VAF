# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The declared payload fields of the frames beyond the live views, pinned across every copy.

web/app/page.tsx rebuilds a frame key by key from `data`, typed by the generated `ServerFrame`,
whose values are untyped: the type refuses a stray read, but a field a producer adds and the
rebuild does not copy is no error anywhere, it is absent. That is how the confirmation
dialog's redaction notes once never reached the dialog. The live views are pinned in
tests/test_live_view_wire_types.py; this file pins the other frames whose producers build
literal payloads:

- the framework's events, `vaf.core.agent_events.VAF_EVENT_FIELDS`: `gate_required` (the sink's
  vocabulary, built by the tool dispatch and the confirmation store), and the port's
  `model_download_progress`, `model_download_done`, `speaker_confirm_pending` and the Workflow
  Runtime panel's `workflow_start`, `workflow_update`, `workflow_output_stream` and
  `workflow_done`;
- the server's own frames, `vaf.harness.ws_protocol.SERVER_OWN_PAYLOAD_FIELDS`:
  `maintenance_progress`, `workflow_run_state`, `workflow_error`, the four waiting places
  `chat_wait`, `stt_wait`, `voice_call_wait` and `document_preview_wait`, and
  `history_update`;
- the nested objects, `PAYLOAD_SHAPES`, `PAYLOAD_NESTED` and `SHAPE_NESTED` beside them:
  `history_update`'s `chatWait`, of the shape `chat_wait_place`, and its `messages`, a list of
  `history_message` (a chat's transcript elements), each with its lists of `history_image` and
  `history_file`.

Every copy is pinned to the declaration: the producers' literals with the builders they spread
(`_SPREAD_BUILDERS`), the builder of each nested shape and of each list of one, the functions
that lay out a chat's transcript (which build no element of their own), the live record's
prompts, the reader branch's reads (both ways, nested reads included, in the one /ws listener
that handles the type), the page's element rebuild (`historyMessage`), the page's maintenance
banner type, the registry's union, the web listener's required fields, the terminal's gate
screen, history reader and transcript replay, and the canonical doc row. The calls a payload
reaches the port through are pinned too: the port's own `publish` and `announce_to_account`, or
a wrapper that passes its `data` on unchanged (`_PASS_THROUGH`), so a wrapper cannot add a key
the scan of its call sites does not see. The waiting places' sender hands its frame builder's
payload on unchanged.
"""
import ast
import functools
import importlib.util
import re
import types
from pathlib import Path

import pytest

from _page_frames import (PAGE, PAGE_EXTRAS, PAGE_UNREAD, _bound_builder, _branch_of,
                          _code_text, _function_text, _module_def, _nested_reads_of,
                          _nested_unreadable_of, _trees, followed_builders, frame_producers,
                          function_reads, function_unreadable, nested_sources,
                          page_nested_reads, page_nested_unreadable, page_reads,
                          page_unreadable, producer_callees, reader, shape_builder_keys,
                          shape_builder_literals, shape_builder_sources)
from vaf.core.agent_events import UI_EVENT_TYPES, VAF_EVENT_FIELDS
from vaf.core.progress import VAF_LIVE_VIEW_FIELDS, VAF_LIVE_VIEW_TYPES
from vaf.harness import ws_protocol
from vaf.harness.ws_protocol import ROUTING_KEYS

ROOT = Path(__file__).resolve().parents[1]
AGENT_BRIDGE = ROOT / "vaf" / "cli" / "tui_app" / "agent_bridge.py"
SERVICE_BRIDGE = ROOT / "vaf" / "cli" / "tui_app" / "service_bridge.py"
WEB_SERVER = "vaf/harness/web_server.py"
LIVE_VIEW = "vaf/harness/live_view.py"
LIVE_VIEW_TS = ROOT / "web" / "components" / "chat" / "liveView.ts"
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
    "chat_wait": {"eta_ms", "more", "position", "waited_ms"},
    "stt_wait": {"eta_ms", "position", "waited_ms"},
    "voice_call_wait": {"eta_ms", "position", "resource", "waited_ms"},
    "document_preview_wait": {"eta_ms", "name", "position", "waited_ms"},
    "history_update": {"autoLoad", "chatWait", "currentStatus", "isActive", "live", "messages"},
}
_DECLARED = {**_EVENTS, **_SERVER_OWN}
# The nested objects, literal for the same reason: shape -> fields, type -> field -> shape
# reference, and shape -> field -> shape reference.
_SHAPES = {
    "chat_wait_place": {"eta_ms", "more", "position"},
    "history_message": {"content", "files", "images", "kind", "role", "round", "roundAnswer",
                        "timestamp", "toolId", "toolName", "toolStatus", "turnId"},
    "history_image": {"name", "url"},
    "history_file": {"name", "path", "purpose", "toolId"},
}
_NESTED = {"history_update": {"chatWait": "chat_wait_place", "messages": "history_message[]"}}
_SHAPE_NESTED = {"history_message": {"files": "history_file[]", "images": "history_image[]"}}
# The keys every object of a shape carries, whichever builder made it: each returned literal
# holds them itself.
_ALWAYS = {
    "chat_wait_place": {"eta_ms", "more", "position"},
    "history_message": {"content", "role", "timestamp"},
    "history_image": {"name", "url"},
    "history_file": {"name", "path"},
}

# The builders whose `**` spread the producer scan follows into their dict-literal returns:
# the waiting places' one projection of `vaf.WaitInfo`, and the activity fields every
# history_update built from the stored transcript shares. A stale entry fails
# test_the_followed_builders_are_still_there.
_SPREAD_BUILDERS = frozenset({
    (WEB_SERVER, "_wait_place"),
    (WEB_SERVER, "_session_activity"),
})
# The builders of each nested shape: every value of a nested field is a call of one of them.
_SHAPE_BUILDERS = {
    "chat_wait_place": {(WEB_SERVER, "_session_chat_wait")},
    # A stored message, a round of a turn stored per round, a message the store does not hold.
    "history_message": {(WEB_SERVER, "_stored_entry"), (WEB_SERVER, "_round_entry"),
                        (WEB_SERVER, "_prompt_entry")},
    "history_image": {(WEB_SERVER, "_projected_image")},
    "history_file": {(WEB_SERVER, "_file_chip")},
}
# The keys written into an object of a shape after its builder made it, each by its one writer:
# an answer's files (pinned by test_the_history_list_functions_build_no_element_of_their_own)
# and a prompt's turn (pinned by test_the_prompts_keep_their_shape).
_SHAPE_WRITERS = {"history_message": {"files": (WEB_SERVER, "_attach_created_files"),
                                      "turnId": (LIVE_VIEW, "set_prompt")}}
# The one builder of a list of a shape (`<shape>[]`): every value of a list field is a call of
# it (a frame may also send `[]`).
_LIST_BUILDERS = {"history_message": (WEB_SERVER, "_history_projection"),
                  "history_image": (WEB_SERVER, "_projected_images")}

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
# keys there. Only for the callee check below; a stale pair fails it. A `(file, "**<name>")`
# pair excuses a spread of that plain name in a site literal of that file (the scan reads the
# site's own keys): the web server's direct reply to a browser start or stop spreads the
# lease manager's verdict, which the interactive browser's anchor proves is a `lease_state`.
_VIEW_ANCHORS = {
    "coder_state": {("vaf/tools/coder.py", "StatePublisher")},
    "research_state": {("vaf/tools/research_agent.py", "StatePublisher")},
    "document_state": {("vaf/tools/document_agent.py", "StatePublisher")},
    "librarian_state": {("vaf/tools/librarian.py", "StatePublisher")},
    "learn_state": {("vaf/tools/learn_job.py", "StatePublisher")},
    "browser_state": {("vaf/tools/browser_agent.py", "publish")},
    "subagent_update": {("vaf/tools/coder.py", "StatePublisher")},
    "browser_interactive_state": {("vaf/core/browser_interactive.py", "publish"),
                                  ("vaf/harness/web_server.py", "**_bi_result")},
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
    naming the line; a `**extra` in web_interface.py's maintenance frame - red; a decorator on
    web_server.py's `_wait_place` - red; `_wait_place = _wait_place` after its def - red."""
    sites, _ = frame_producers(kind, _NOT_PRODUCERS, builders=_SPREAD_BUILDERS)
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
    sites, _ = frame_producers(kind, _NOT_PRODUCERS, builders=_SPREAD_BUILDERS)
    assert sites, f"anchor lost: no producer of {kind} under vaf/"
    built = set().union(*(_site_keys(kind, keys) for _, keys in sites))
    assert built == _declared(kind), (
        f"{kind}: declared but built by no producer: {sorted(_declared(kind) - built)}. Remove "
        "the field from the declaration (a removal is a /ws break: CHANGELOG line, and the page "
        "stops reading it), or build it in a producer")


def test_the_non_producers_are_still_there() -> None:
    """A listed non-producer that no longer exists is a stale allowance.
    MUTATION: add an unused ("vaf/x.py", "f") to _NOT_PRODUCERS - red."""
    excused = set().union(*(frame_producers(kind, _NOT_PRODUCERS, builders=_SPREAD_BUILDERS)[1]
                            for kind in _DECLARED))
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
        "interface or the server (ROUTING_KEYS in vaf/harness/ws_protocol.py); remove it from "
        "the set")


_STAMPING_MODULES = ("vaf/harness/web_interface.py", "vaf/harness/web_server.py")


def _stored_string_keys(rel: str) -> set:
    """The string keys `rel` stores by subscript, `<x>["<key>"] = ...`."""
    keys = set()
    for node in ast.walk(ast.parse((ROOT / rel).read_bytes())):
        targets = node.targets if isinstance(node, ast.Assign) else (
            [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else [])
        for target in targets:
            if (isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant)
                    and isinstance(target.slice.value, str)):
                keys.add(target.slice.value)
    return keys


def test_the_routing_keys_are_registered() -> None:
    """The routing stamps are one registry entry, which the generated frame types, the
    snapshot and these guards all read, and each is a stamp the web interface or the server
    really writes. MUTATIONS: add "turnId" to ROUTING_KEYS - red; put a local ROUTING_KEYS back
    into tests/_page_frames.py - red; rename every `roomId` store of web_interface.py and
    web_server.py (five) to `room_id` - red."""
    import _page_frames

    assert ws_protocol.ROUTING_KEYS == frozenset({"roomId", "sessionId"})
    assert _page_frames.ROUTING_KEYS is ws_protocol.ROUTING_KEYS, (
        "tests/_page_frames.py holds a ROUTING_KEYS of its own; import the registry's")
    stored = set().union(*(_stored_string_keys(rel) for rel in _STAMPING_MODULES))
    dead = sorted(ws_protocol.ROUTING_KEYS - stored)
    assert not dead, (
        f"ROUTING_KEYS names {dead}, which neither {' nor '.join(_STAMPING_MODULES)} stores "
        "into a frame; remove the dead stamp from vaf/harness/ws_protocol.py")


_IDENT = r"[A-Za-z_$][\w$]*"


def _frame_names(code: str) -> list:
    """`data` and every name bound to the whole frame in `code`: `const d = data;`, `d = data;`,
    `const v: T = data;`, a parenthesised `(data)`, and an alias of an alias."""
    names = ["data"]
    while True:
        found = []
        for name in names:
            bind = re.compile(r"(?:(?<![\w$.])(?:const|let|var)\s+|(?<![\w$.=!<>]))(" + _IDENT
                              + r")\s*(?::\s*[^=;]+?\s*)?=\s*(?:\(\s*)*" + re.escape(name)
                              + r"(?:\s*\))*\s*;")
            found += [match.group(1) for match in bind.finditer(code)]
        new = [name for name in dict.fromkeys(found) if name not in names]
        if not new:
            return names
        names += new


def _frame_escapes(body: str) -> tuple:
    """(casts, spreads, typed declarations, typed views) of the frame and its aliases in a
    handler's code: what would hand a read past the generated frame type.

    - a cast or a non-null assertion, bare or in parentheses: `data as any`, `data!.x`,
      `(data) as any`, `(d as any).x` after `const d = data;` (`data !== x` and `data != x`
      are comparisons);
    - a spread of the whole frame (`{...data}`), a copy a cast could then widen; a spread of a
      field (`...data.stats`) is a read like any other;
    - a typed declaration of an alias apart from its binding (`let d: any; d = data;`), which
      widens the frame with no cast;
    - a typed binding (`const v: T = data;`), a view the dispatch does not narrow.

    Comments and string text are dropped first (`_code_text`), so a sentence that names the
    frame is no finding. Named boundary: only a plain binding is followed (`const d = data;`,
    `d = data;`, `const v: T = data;`, in parentheses or not). Any other expression the frame
    goes into is not: a call (`pick(data)`, `((f: any) => f)(data)`,
    `JSON.parse(JSON.stringify(data))`), a ternary (`c ? data : data`), `Object.assign({}, data)`.
    For a call the compiler checks the argument against the parameter's type, so the escape
    needs a parameter typed `any` or a cast inside the callee."""
    code = _code_text(body)
    casts, spreads, declared, views = [], [], [], []
    names = _frame_names(code)
    bound = r"\s*=\s*(?:\(\s*)*(?:" + "|".join(map(re.escape, names)) + r")(?:\s*\))*\s*;"
    for name in names:
        n = re.escape(name)
        if name != "data":
            # A typed declaration of the alias that is not itself the binding of the frame.
            declared += [m.group(0) for m in re.finditer(
                r"(?<![\w$.])(?:const|let|var)\s+" + n + r"\s*:[^;]*;", code)
                if not re.search(bound + r"$", m.group(0))]
        casts += [m.group(0) for m in re.finditer(
            r"(?<![\w$.])" + n + r"\s*(?:as\b|!(?!=))"
            r"|(?<![\w$.)\]])(?:\(\s*)+" + n + r"\s*(?:\)\s*)+(?:as\b|!(?!=))", code)]
        spreads += [m.group(0) for m in re.finditer(
            r"\.\.\.\s*(?:\(\s*)*" + n + r"(?![\w$])(?!\s*(?:\?\.|\.|\[))", code)]
        views += [m.group(1) for m in re.finditer(
            r"(?<![\w$.])(?:const|let|var)\s+" + _IDENT + r"\s*:\s*([^=;]+?)\s*=\s*(?:\(\s*)*"
            + n + r"(?:\s*\))*\s*;", code)]
    return casts, spreads, declared, views

# Each listener's handler: from its head to the end of the code that dispatches on the frame.
_LISTENER_SLICES = {
    "web/app/page.tsx": ("        const handleFrame = (data: HandledFrame) => {",
                         "        socket.onclose = () => {"),
    "web/components/VoiceCallLayer.tsx": ("        const handler = (ev: MessageEvent) => {",
                                          "        ws.addEventListener('message', handler);"),
    "web/components/VoiceEnrollmentCall.tsx": ("        const handler = (ev: MessageEvent) => {",
                                               "        ws.addEventListener('message', handler);"),
}


def _listener_slice(rel: str) -> str:
    src = (ROOT / rel).read_text(encoding="utf-8")
    start, end = _LISTENER_SLICES[rel]
    assert src.count(start) == 1, f"anchor lost: {rel} {start.strip()!r}"
    begin = src.index(start)
    assert src.find(end, begin) != -1, f"anchor lost: {rel} {end.strip()!r}"
    return src[begin:src.index(end, begin)]


def test_every_listener_types_its_frames() -> None:
    """Every /ws listener types its frame with the generated `ServerFrame`, so a read of a
    field a declared frame does not carry fails `npm run build`, and no cast hands a read past
    it (``_frame_escapes``, which names its boundary). The one untyped view is the room worker
    card's, the single read across frame types before the dispatch narrows the frame.
    MUTATIONS: revert VoiceEnrollmentCall.tsx's frame to `let data: any;` - red; add
    `const d = data as any;` in a page branch - red; add `(data) as any;` - red; add
    `({...data} as any).zz;` - red; add `const dz = data; (dz as any).zz;` - red; add
    `const dz = data; const dy = dz; dy!.zz;` - red; add `let dr: any; dr = data; dr.zz;` -
    red; add a second
    `const v: Record<string, WireValue> = data;` to the page's handler - red; revert the
    handler head to `(data: any)` - red."""
    assert set(_LISTENER_SLICES) == set(_socket_consumers()), (
        "the /ws listeners changed (SOCKET_CONSUMERS in scripts/wire_contract.py); name the new "
        "listener's handler in _LISTENER_SLICES and type its frame with ServerFrame")
    for rel in sorted(_LISTENER_SLICES):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert src.count("let data: ServerFrame;") == 1, (
            f"{rel} does not type its frame as `let data: ServerFrame;` exactly once")
        assert not re.search(r"let data\s*:\s*any\b", src), (
            f"{rel} types a frame as `any`; type it `ServerFrame` from `@/lib/wsProtocol`")
        casts, spreads, declared, views = _frame_escapes(_listener_slice(rel))
        assert not casts, f"{rel}'s handler casts the frame ({casts}); read it as its type allows"
        assert not declared, (
            f"{rel}'s handler declares an alias of the frame with a type of its own ({declared}); "
            "read the frame itself, where the dispatch narrows it")
        assert not spreads, (
            f"{rel}'s handler copies the whole frame ({spreads}); read its fields by name")
        expected = ["Record<string, WireValue>"] if rel == "web/app/page.tsx" else []
        assert views == expected, (
            f"{rel}'s handler binds the frame to the typed views {views}, expected {expected}: "
            "the room worker card's is the only read across frame types; read a declared "
            "frame inside its branch, where the dispatch narrows it")
    page = PAGE.read_text(encoding="utf-8")
    assert page.count("type HandledFrame = ServerFrame & { replay?: boolean };") == 1
    assert page.count("const handleFrame = (data: HandledFrame) => {") == 1


# ── the nested objects ──────────────────────────────────────────────────────

_SHAPE_NAME = re.compile(r"[a-z][a-z_0-9]*")
_FIELD_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


_REFERENCE = re.compile(r"([a-z][a-z_0-9]*)(\[\])?")


def _referenced(ref: str) -> str:
    """The shape a reference names: `<shape>` or `<shape>[]`."""
    match = _REFERENCE.fullmatch(ref) if isinstance(ref, str) else None
    assert match is not None, f"{ref!r} is no shape reference (<shape> or <shape>[])"
    return match.group(1)


def test_the_declared_shapes_and_nesting() -> None:
    """The nested tables are read-only at both levels, equal the literal tables here, nest
    only declared fields of declared types and shapes, use every shape, follow the generator's
    name rules and hold no routing stamp. MUTATIONS: nest chatWait under chat_wait instead of
    history_update - red; add an unused shape - red; name a shape "ChatPlace" - red; write
    messages as "history_message" (no `[]`) - red; nest a field the shape does not declare in
    SHAPE_NESTED - red."""
    shapes, nested = ws_protocol.PAYLOAD_SHAPES, ws_protocol.PAYLOAD_NESTED
    shape_nested = ws_protocol.SHAPE_NESTED
    for table in (shapes, nested, shape_nested):
        assert isinstance(table, types.MappingProxyType)
    for name, table in (("PAYLOAD_NESTED", nested), ("SHAPE_NESTED", shape_nested)):
        assert all(isinstance(inner, types.MappingProxyType) for inner in table.values()), (
            f"a nesting of {name} is a plain dict; wrap it in MappingProxyType")
    assert all(isinstance(fields, frozenset) for fields in shapes.values())
    assert {shape: set(fields) for shape, fields in shapes.items()} == _SHAPES
    assert {kind: dict(inner) for kind, inner in nested.items()} == _NESTED
    assert {shape: dict(inner) for shape, inner in shape_nested.items()} == _SHAPE_NESTED
    for kind, inner in nested.items():
        assert kind in ws_protocol.PAYLOAD_FIELDS, (
            f"PAYLOAD_NESTED names {kind!r}, no declared type")
        for field, ref in inner.items():
            assert field in ws_protocol.PAYLOAD_FIELDS[kind], (
                f"PAYLOAD_NESTED[{kind!r}] nests {field!r}, which is no declared field of it")
            assert _referenced(ref) in shapes, (
                f"{kind}.{field} names {ref!r}, which is no declared shape")
    for owner, inner in shape_nested.items():
        assert owner in shapes, f"SHAPE_NESTED names {owner!r}, no declared shape"
        for field, ref in inner.items():
            assert field in shapes[owner], (
                f"SHAPE_NESTED[{owner!r}] nests {field!r}, which is no field of the shape")
            assert _referenced(ref) in shapes, (
                f"{owner}.{field} names {ref!r}, which is no declared shape")
    used = {_referenced(ref) for table in (nested, shape_nested) for inner in table.values()
            for ref in inner.values()}
    assert used == set(shapes), f"shapes no nesting uses: {sorted(set(shapes) - used)}"
    for shape, fields in shapes.items():
        assert _SHAPE_NAME.fullmatch(shape), (
            f"shape name {shape!r} does not follow the type names' rule [a-z][a-z_0-9]*")
        bad = sorted(field for field in fields if not _FIELD_NAME.fullmatch(field))
        assert not bad, f"{shape}: fields the generator cannot carry: {bad}"
        assert not fields & ROUTING_KEYS, (
            f"{shape} holds the routing stamps {sorted(fields & ROUTING_KEYS)}; remove them")


def _any_def(rel: str, name: str) -> ast.AST:
    """The one function or method named `name` anywhere in `rel`."""
    defs = [node for node in ast.walk(_tree(rel))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    assert len(defs) == 1, f"anchor lost: {rel} has {len(defs)} `def {name}`"
    return defs[0]


def _key_writes(func: ast.AST) -> list:
    """What `func` writes into a dict by key: `x["k"] = ...` stores and `x.setdefault("k",
    ...)` calls, as `(receiver, key)`; a computed key is `(receiver, None)`."""
    found = []
    for node in ast.walk(func):
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            key = node.slice.value if isinstance(node.slice, ast.Constant) else None
            found.append((ast.unparse(node.value), key))
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr == "setdefault" and node.args):
            key = node.args[0].value if isinstance(node.args[0], ast.Constant) else None
            found.append((ast.unparse(node.func.value), key))
    return found


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_every_shape_builder_builds_its_fields(shape: str) -> None:
    """The returns of the shape's builders (a dict literal, a name bound once to one and
    stored into by literal keys only, or None) build only its fields, each returned literal
    holds the keys every object of the shape carries (`_ALWAYS`), and the builders with the
    writers that add a key afterwards (`_SHAPE_WRITERS`, each of which writes its key) build
    every field. MUTATIONS: add "waited_ms" to _session_chat_wait's literal - red; a decorator
    on _session_chat_wait - red; `entry["x"] = 1` in _stored_entry - red; store a computed
    key in _file_chip - red (raises); drop `name` from _projected_image's first literal - red;
    drop `files` from _SHAPE_WRITERS - red; make _attach_created_files write the chips under
    another key - red."""
    built = set()
    for rel, name in sorted(_SHAPE_BUILDERS[shape]):
        keys, _ = shape_builder_keys(rel, name)
        assert keys, f"anchor lost: {rel} {name} returns no dict literal"
        beyond = keys - _SHAPES[shape]
        assert not beyond, (
            f"{rel} {name} builds {sorted(beyond)} into {shape}, which the shape does not "
            "declare; declare the field in PAYLOAD_SHAPES (vaf/harness/ws_protocol.py) and read "
            "it in the page in the same change, or drop it")
        for literal in shape_builder_literals(rel, name):
            short = _ALWAYS[shape] - literal
            assert not short, (
                f"{rel} {name} returns a {shape} whose literal lacks {sorted(short)}, which "
                "every object of the shape carries; build them in the literal")
        built |= keys
    for key, (rel, name) in sorted(_SHAPE_WRITERS.get(shape, {}).items()):
        assert key in _SHAPES[shape], f"_SHAPE_WRITERS names {key!r}, no field of {shape}"
        written = {k for _, k in _key_writes(_any_def(rel, name))}
        assert key in written, (
            f"{rel} {name} no longer writes {key!r} into a {shape}; adapt _SHAPE_WRITERS")
        built.add(key)
    assert built == _SHAPES[shape], (
        f"{shape}: declared but built by no builder: {sorted(_SHAPES[shape] - built)}")


_NESTINGS = sorted([("frame", kind, field) for kind, inner in _NESTED.items() for field in inner]
                   + [("shape", shape, field) for shape, inner in _SHAPE_NESTED.items()
                      for field in inner])


@pytest.mark.parametrize("table,owner,field", _NESTINGS)
def test_the_nested_fields_come_from_their_builders(table: str, owner: str, field: str) -> None:
    """Every value of a nested field is a call of its builder: of a builder of its shape for
    one object (`<shape>`), of the shape's list builder for a list (`<shape>[]`; a frame may
    send `[]` too). A frame's field is read in the type's site literals and the builders they
    spread, a shape's field in the shape's builders; a field a writer adds afterwards
    (`_SHAPE_WRITERS`) is set by no builder. MUTATIONS: set "chatWait": None in
    _session_activity - red; `"messages": list(_history_projection(...))` in the forget
    repaint - red (raises); `entry["images"] = list(meta["images"])` in _stored_entry - red
    (raises)."""
    ref = (_NESTED if table == "frame" else _SHAPE_NESTED)[owner][field]
    shape, is_list = ref.removesuffix("[]"), ref.endswith("[]")
    if table == "frame":
        sources = nested_sources(owner, field, _NOT_PRODUCERS, _SPREAD_BUILDERS,
                                 empty_list=is_list)
        assert sources, f"anchor lost: no producer of {owner} sets {field}"
    else:
        sources = set().union(*(shape_builder_sources(rel, name, field)
                                for rel, name in sorted(_SHAPE_BUILDERS[owner])))
        if field in _SHAPE_WRITERS.get(owner, {}):
            assert not sources, (
                f"{owner}.{field} is set by {sorted(sources)}, but its writer "
                f"{_SHAPE_WRITERS[owner][field]} adds it; set it in one place")
            return
        assert sources, f"anchor lost: no builder of {owner} sets {field}"
    if is_list:
        allowed = {_LIST_BUILDERS[shape]} | ({(WEB_SERVER, None)} if table == "frame" else set())
    else:
        allowed = _SHAPE_BUILDERS[shape]
    wrong = sorted((where, callee) for where, callee in sources if callee not in allowed)
    assert not wrong, (
        f"{owner}.{field} is made by {wrong}, not by {sorted(allowed, key=str)}, the builder "
        f"of {ref}; build the value there and call that builder")


def _body(func: ast.AST) -> list:
    """The statements of `func` without its docstring, as source text."""
    return [ast.unparse(node) for node in func.body
            if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))]


def test_the_list_builders_build_from_their_element_builders() -> None:
    """A user message's images are the objects `_projected_image` returns, in stored order, the
    ones it refuses (None) left out; nothing else reaches the list. The transcript's list is
    pinned by test_the_history_list_functions_build_no_element_of_their_own. MUTATION: filter
    with `if image` - red."""
    images = _function(WEB_SERVER, "_projected_images")
    assert _body(images) == ["return [image for image in map(_projected_image, images or []) "
                             "if image is not None]"], _body(images)
    assert set(_LIST_BUILDERS) == {"history_message", "history_image"}


# The functions that lay out a chat's transcript from the elements the builders make, and
# every place they put a value into a list or write a key, as written. A value from an element
# builder is written `<builder>(...)`: its arguments are the builder's business.
_LIST_FUNCTIONS = ("_history_projection", "_expand_turn_rounds", "_attach_created_files")
_ELEMENT_BUILDERS = frozenset(name for shape in ("history_message", "history_file")
                              for _, name in _SHAPE_BUILDERS[shape])
_LIST_PUTS = {
    "_history_projection": ["aux.append({...})", "out.append(_prompt_entry(...))",
                            "out.append(_stored_entry(...))", "out.extend(prompts)"],
    "_expand_turn_rounds": ["head.append(prior)", "laid_out.append(_round_entry(...))",
                            "laid_out.extend(tools.pop(call_id, []))", "result.append(entry)",
                            "result.extend(laid_out)", "result_aux.append(info)",
                            "result_aux.extend(({} for _ in laid_out))",
                            "tools.setdefault(str(prior.get('toolId')), []).append(prior)"],
    "_attach_created_files": ["assistants.append(i)", "files.append(chip)"],
}
_LIST_KEY_WRITES = {
    "_history_projection": [],
    "_expand_turn_rounds": [("tools", None)],
    "_attach_created_files": [("last_of_turn", None), ("out[idx]", "files")],
}


def _puts(func: ast.AST) -> list:
    out = []
    for node in ast.walk(func):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("append", "extend", "insert")):
            continue
        value = node.args[-1] if node.args else None
        receiver = ast.unparse(node.func.value)
        if isinstance(value, ast.Dict) and receiver == "aux":
            out.append(f"{receiver}.{node.func.attr}({{...}})")
        elif _builder_name(value) in _ELEMENT_BUILDERS:
            out.append(f"{receiver}.{node.func.attr}({_builder_name(value)}(...))")
        else:
            out.append(ast.unparse(node))
    return sorted(out)


def _builder_name(node) -> str:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        return node.func.id
    return ""


def test_the_history_list_functions_build_no_element_of_their_own() -> None:
    """The functions that lay out the transcript put into its lists only what an element
    builder made, an element they already hold, or the live record's prompts, and build no
    object of their own: their one non-empty dict literal is the per-entry bookkeeping beside
    the list (`aux`), they copy no dict, and the only key they write into an element is
    `files`, a list that receives only `_file_chip`'s chips. MUTATIONS:
    `out.append({"role": "user", "content": "x"})` in _history_projection - red;
    `out[idx]["y"] = 1` in _attach_created_files - red; `prior["z"] = 1` in
    _expand_turn_rounds - red; `files.append(dict(chip))` - red; `out.extend(prompts)` before
    the thinking block - red."""
    for name in _LIST_FUNCTIONS:
        func = _function(WEB_SERVER, name)
        assert _puts(func) == sorted(_LIST_PUTS[name]), (
            f"{name} puts {_puts(func)} into its lists, expected {sorted(_LIST_PUTS[name])}: "
            "a transcript element comes from its builder (_SHAPE_BUILDERS); build a new element "
            "there and append that builder's call")
        dicts = [node for node in ast.walk(func) if isinstance(node, ast.Dict) and node.keys]
        expected = 1 if name == "_history_projection" else 0
        assert len(dicts) == expected, (
            f"{name} builds {[ast.unparse(d)[:60] for d in dicts]}: an element is built by its "
            "builder only")
        if dicts:
            assert {k.value for k in dicts[0].keys} == {"tool_call_ids", "rounds"}, (
                ast.unparse(dicts[0]))
        copies = [ast.unparse(node)[:60] for node in ast.walk(func)
                  if isinstance(node, ast.DictComp)
                  or (_builder_name(node) == "dict")]
        assert not copies, f"{name} copies a dict ({copies}); build the element in its builder"
        augmented = [ast.unparse(node) for node in ast.walk(func)
                     if isinstance(node, ast.AugAssign) and isinstance(node.op, (ast.Add,
                                                                                ast.BitOr))]
        assert not augmented, f"{name} grows a list or a dict in place: {augmented}"
        writes = sorted(_key_writes(func), key=str)
        updates = [ast.unparse(node) for node in ast.walk(func)
                   if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                   and node.func.attr in ("update", "__setitem__", "__ior__")]
        assert writes == sorted(_LIST_KEY_WRITES[name], key=str) and not updates, (
            f"{name} writes {writes} {updates}, expected {_LIST_KEY_WRITES[name]}: an element "
            "gets its keys from its builder")
    attach = _function(WEB_SERVER, "_attach_created_files")
    assert _bound_builder(attach, "chip") == "_file_chip", (
        "the chip _attach_created_files puts on an answer is no longer bound once to "
        "_file_chip(...)")
    bound = [ast.unparse(node) for node in ast.walk(attach)
             if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "files"
                                                     for t in node.targets)]
    assert bound == ["files = out[idx].setdefault('files', [])"], bound
    # The prompts go last, after the thinking chat's reply, as the live chat showed them.
    projection = _function(WEB_SERVER, "_history_projection")
    assert _body(projection)[-2:] == ["out.extend(prompts)", "return out"], (
        _body(projection)[-2:])


def test_the_followed_builders_are_still_there() -> None:
    """Every pinned spread builder is followed by some declared type's scan, and every shape
    builder, list builder and writer still exists. MUTATION: add an unused (web_server.py,
    "_x") to _SPREAD_BUILDERS - red; drop _session_activity from it - red (the forget
    repaint's spread raises)."""
    followed = set().union(*(followed_builders(kind, _NOT_PRODUCERS, builders=_SPREAD_BUILDERS)
                             for kind in _DECLARED))
    assert followed == set(_SPREAD_BUILDERS), (
        f"_SPREAD_BUILDERS lists {sorted(set(_SPREAD_BUILDERS) - followed)}, which no declared "
        "frame spreads any more; remove the entry")
    for shape, pairs in sorted(_SHAPE_BUILDERS.items()):
        for rel, name in sorted(pairs):
            defs = [node for node in _tree(rel).body
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name == name]
            assert len(defs) == 1, f"anchor lost: {rel} has {len(defs)} `def {name}` ({shape})"
    for rel, name in sorted(_LIST_BUILDERS.values()):
        _function(rel, name)
    for writers in _SHAPE_WRITERS.values():
        for rel, name in writers.values():
            _any_def(rel, name)


# Synthetic modules for the rule a followed builder (and a shape's builder) obeys: its name is
# its one module-level, undecorated def and nothing else in the file binds it. `_b` is the
# builder; each refused module breaks the rule one way.
_BUILDER = "def _b(x):\n    return {\"a\": 1}\n"
_BUILDER_REFUSED = {
    "decorator": "@wrap\n" + _BUILDER,
    "assignment before": "_b = None\n" + _BUILDER,
    "assignment after": _BUILDER + "_b = wrap(_b)\n",
    "augmented assignment": _BUILDER + "_b += 1\n",
    "del": _BUILDER + "del _b\n",
    "walrus": _BUILDER + "if (_b := 1):\n    pass\n",
    "for target": _BUILDER + "for _b in []:\n    pass\n",
    "with target": _BUILDER + "with open(\"f\") as _b:\n    pass\n",
    "import as": "import os as _b\n" + _BUILDER,
    "from import as": "from os import path as _b\n" + _BUILDER,
    "star import": "from os import *\n" + _BUILDER,
    "class": "class _b:\n    pass\n" + _BUILDER,
    "second def": _BUILDER + "def f():\n    def _b():\n        return {}\n",
    "nested only": "def f():\n    def _b():\n        return {}\n",
    "parameter": _BUILDER + "def f(_b):\n    return _b\n",
    "lambda parameter": _BUILDER + "f = lambda _b: _b\n",
    "global": _BUILDER + "def f():\n    global _b\n",
    "except as": _BUILDER + "try:\n    pass\nexcept Exception as _b:\n    pass\n",
    "match capture": _BUILDER + "match 1:\n    case _b:\n        pass\n",
    "match as": _BUILDER + "match 1:\n    case 1 as _b:\n        pass\n",
    "match star": _BUILDER + "match []:\n    case [*_b]:\n        pass\n",
    "match mapping rest": _BUILDER + "match {}:\n    case {**_b}:\n        pass\n",
}


def test_a_builder_alone_is_accepted() -> None:
    """The builder's def with calls and loads of its name, and other names bound every way."""
    src = (_BUILDER + "def f(y):\n    v = _b(y)\n    w = [_b]\n    for k in []:\n"
           "        pass\n    return v, w\n" + "import os as other\n")
    tree = ast.parse(src)
    problems: list = []
    func = _module_def(tree, "m.py", "_b", "m.py", problems)
    assert not problems, problems
    assert func is tree.body[0]


@pytest.mark.parametrize("case", sorted(_BUILDER_REFUSED))
def test_a_builder_bound_beside_its_def_is_refused(case: str) -> None:
    """MUTATIONS, each in tests/_page_frames.py `_module_def`, each turning its row red: drop
    the decorator check (decorator); drop ast.ClassDef from the definitions (class); drop the
    module-level check (nested only); drop the Name store check (the assignment, del, walrus,
    for and with rows); drop the parameter check (both parameter rows); drop the global, the
    import, the star-import, the except, the match-capture and the match-mapping checks."""
    problems: list = []
    _module_def(ast.parse(_BUILDER_REFUSED[case]), "m.py", "_b", "m.py", problems)
    assert problems, f"{case}: the builder rule accepted a module that binds _b beside its def"


# A site literal with a spread, and what each `not_producers` makes of it: the keys read, or
# None when the scan must refuse the spread.
_SPREAD_SITE = 'def f(s, v):\n    send({"type": "k", "sessionId": s, **v})\n'
_SPREAD_EXCUSES = [
    ("**v", "m.py", _SPREAD_SITE, {"sessionId"}),
    ("**w", "m.py", _SPREAD_SITE, None),
    ("**v", "other.py", _SPREAD_SITE, None),
    ("**v", "m.py", _SPREAD_SITE.replace("**v", "**v.x"), None),
]


@pytest.mark.parametrize("spread,file,src,keys", _SPREAD_EXCUSES,
                         ids=["named", "other name", "other file", "attribute"])
def test_a_proven_spread_is_excused_by_name_only(spread, file, src, keys) -> None:
    """`(file, "**<name>")` excuses a spread of exactly that plain name in that file: it adds
    no key, the site's own keys are still read, and the pair is reported as excused. Another
    name, another file and an attribute are refused. MUTATIONS: drop the `isinstance(value,
    ast.Name)` check in tests/_page_frames.py `_literal_keys` - the `**v.x` row goes red
    (an error, ast.Attribute has no id); excuse without recording it - the first row goes
    red."""
    from _page_frames import _Reading, _literal_keys

    tree = ast.parse(src)
    site = next(node for node in ast.walk(tree) if isinstance(node, ast.Dict))
    reading = _Reading(frozenset(), frozenset({(file, spread)}))
    parents = {child: parent for parent in ast.walk(tree)
               for child in ast.iter_child_nodes(parent)}
    found = _literal_keys(site, "m.py:2", reading, "m.py", tree, parents)
    if keys is None:
        assert reading.problems and not reading.excused, (reading.problems, reading.excused)
    else:
        assert not reading.problems, reading.problems
        assert found == keys
        assert reading.excused == {(file, spread)}


def _function(rel: str, name: str) -> ast.AST:
    defs = [node for node in _tree(rel).body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    assert len(defs) == 1, f"anchor lost: {rel} has {len(defs)} module-level `def {name}`"
    return defs[0]


def test_the_wait_sender_passes_the_frame_on() -> None:
    """The producer scan reads the waiting places' frame builders, so the sender they are
    handed to must deliver what they build unchanged: `frame` is used once, as
    `deliver(frame(info))`, `deliver` is the given send or the socket's `send_json`, and the
    chat's send passes its payload straight to the broadcast. MUTATIONS:
    `deliver(dict(frame(info), x=1))` - red; `p = frame(info); p["x"] = 1` - red; put the old
    `_chat_wait_payload` back into `_send_chat_wait` - red."""
    sender = _function(WEB_SERVER, "_queue_wait_sender")
    params = [arg.arg for arg in sender.args.posonlyargs + sender.args.args
              + sender.args.kwonlyargs]
    assert "frame" in params, "anchor lost: _queue_wait_sender(websocket, loop, frame, ...)"
    for gone in ("msg_type", "resource", "extra"):
        assert gone not in params, (
            f"_queue_wait_sender takes {gone!r} again; the frame builder builds every key")
    uses = _names(sender, "frame")
    assert all(isinstance(node.ctx, ast.Load) for node in uses), (
        "_queue_wait_sender rebinds frame")
    assert len(uses) == 1, (
        f"_queue_wait_sender uses frame {len(uses)} times, expected once: deliver(frame(info))")
    calls = [node for node in ast.walk(sender)
             if isinstance(node, ast.Call) and node.func is uses[0]]
    assert len(calls) == 1 and ast.unparse(calls[0]) == "frame(info)", (
        "_queue_wait_sender does not call frame(info)")
    delivered = [node for node in ast.walk(sender) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "deliver"]
    assert [ast.unparse(node) for node in delivered] == ["deliver(frame(info))"], (
        f"_queue_wait_sender hands deliver {[ast.unparse(node) for node in delivered]}, "
        "expected exactly deliver(frame(info))")
    binds = [node for node in ast.walk(sender)
             if isinstance(node, ast.Name) and node.id == "deliver"
             and not isinstance(node.ctx, ast.Load)]
    assigns = [node for node in ast.walk(sender) if isinstance(node, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == "deliver" for t in node.targets)]
    assert len(binds) == 1 and len(assigns) == 1 and ast.unparse(assigns[0].value) == (
        "send if send is not None else lambda payload: websocket.send_json(payload)"), (
        "deliver is no longer exactly the given send or the socket's send_json")
    chat = _function(WEB_SERVER, "_send_chat_wait")
    body = [ast.unparse(node) for node in chat.body
            if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))]
    assert body == ["return manager.broadcast_to_session(session_id, payload)"], (
        f"_send_chat_wait changes the chat_wait frame on its way: {body}")


def _calls(name: str) -> list:
    """`(file, scope, call)` of every call of `name` under vaf/, as a plain name or a method."""
    found = []
    for path, tree in _trees():
        rel = path.relative_to(ROOT).as_posix()
        parents = {child: parent for parent in ast.walk(tree)
                   for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(tree):
            func = getattr(node, "func", None)
            if isinstance(node, ast.Call) and (
                    (isinstance(func, ast.Name) and func.id == name)
                    or (isinstance(func, ast.Attribute) and func.attr == name)):
                scope = parents.get(node)
                while scope is not None and not isinstance(
                        scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    scope = parents.get(scope)
                found.append((rel, scope if scope is not None else tree, node))
    return found


def _is_prompt(scope: ast.AST, node: ast.AST) -> bool:
    """A `_prompt_entry(...)` call, or a name bound once in its function to one."""
    if _builder_name(node) == "_prompt_entry":
        return True
    return isinstance(node, ast.Name) and _bound_builder(scope, node.id) == "_prompt_entry"


def test_the_prompts_keep_their_shape() -> None:
    """A prompt of a running turn reaches the transcript through the live record: it is built
    by `_prompt_entry`, the record stores it with only its turn id (and the bookkeeping keys a
    snapshot strips), and `_history_projection` takes it as it is. MUTATIONS:
    `stored["owner"] = owner` in set_prompt - red; drop the `_` strip in snapshot - red; pass
    a literal dict to the typed prompt's set_prompt - red; `_unstored_prompts` returning
    `dict(p)` copies - red."""
    set_prompt = _any_def(LIVE_VIEW, "set_prompt")
    writes = sorted(k for receiver, k in _key_writes(set_prompt) if receiver == "stored")
    assert writes == ["_expires", "_size", "turnId"], (
        f"LiveViewLedger.set_prompt writes {writes} into the stored prompt; a prompt is a "
        "history_message: build its fields in _prompt_entry")
    bound = [ast.unparse(node.value) for node in ast.walk(set_prompt)
             if isinstance(node, ast.Assign) and any(
                 isinstance(t, ast.Name) and t.id == "stored" for t in node.targets)]
    assert bound == ["_cap(_scrub(dict(entry), env))"], bound
    other = [ast.unparse(node) for node in ast.walk(set_prompt)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
             and node.func.attr in ("update", "setdefault")
             and ast.unparse(node.func.value) == "stored"]
    assert not other, other
    comps = [ast.unparse(node) for node in ast.walk(_any_def(LIVE_VIEW, "snapshot"))
             if isinstance(node, ast.DictComp)]
    assert comps == ["{k: v for k, v in p.items() if not k.startswith('_')}"], comps
    entries = []
    for rel, scope, call in _calls("set_prompt"):
        if rel == LIVE_VIEW:
            continue
        entry = call.args[2] if len(call.args) > 2 else next(
            (kw.value for kw in call.keywords if kw.arg == "entry"), None)
        entries.append(f"{rel}:{call.lineno}")
        assert entry is not None and _is_prompt(scope, entry), (
            f"{rel}:{call.lineno}: set_prompt is handed {ast.unparse(entry) if entry else None}, "
            "no _prompt_entry(...) and no name bound once to one; build the prompt there")
    assert len(entries) >= 2, f"anchor lost: the set_prompt calls {entries}"
    projections = []
    for rel, scope, call in _calls("_history_projection"):
        projections.append(f"{rel}:{call.lineno}")
        assert not call.keywords and len(call.args) <= 3, ast.unparse(call)
        if len(call.args) < 3:
            continue
        prompts = call.args[2]
        ok = _builder_name(prompts) == "_unstored_prompts" or (
            isinstance(prompts, ast.List) and prompts.elts
            and all(_is_prompt(scope, elt) for elt in prompts.elts))
        assert ok, (f"{rel}:{call.lineno}: _history_projection is handed {ast.unparse(prompts)} "
                    "as its prompts; hand it _unstored_prompts(...) or a list of "
                    "_prompt_entry results")
    assert len(projections) >= 3, f"anchor lost: the _history_projection calls {projections}"
    unstored = _function(WEB_SERVER, "_unstored_prompts")
    returns = [node.value for node in ast.walk(unstored) if isinstance(node, ast.Return)]
    assert len(returns) == 1 and isinstance(returns[0], ast.ListComp), (
        [ast.unparse(r) for r in returns])
    comp = returns[0]
    assert (len(comp.generators) == 1 and isinstance(comp.elt, ast.Name)
            and isinstance(comp.generators[0].target, ast.Name)
            and comp.elt.id == comp.generators[0].target.id), (
        f"_unstored_prompts returns {ast.unparse(comp)}: it must hand on the record's prompts "
        "as they are")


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
    callees = producer_callees(kind, _NOT_PRODUCERS | anchors, builders=_SPREAD_BUILDERS)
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
    _, excused = frame_producers(kind, _NOT_PRODUCERS | anchors, builders=_SPREAD_BUILDERS)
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



def _reader_rel(kind: str) -> str:
    return reader(kind).relative_to(ROOT).as_posix()


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_the_page_reads_every_declared_field(kind: str) -> None:
    """MUTATIONS: delete the `args_preview_redacted:` line of the gate branch - red; delete
    the `etaMs:` read of the stt_wait branch - red; remove waited_ms from PAGE_UNREAD for
    stt_wait - red."""
    missing = _declared(kind) - PAGE_UNREAD.get(kind, frozenset()) - page_reads(kind)
    assert not missing, (
        f"{_reader_rel(kind)}'s {kind} branch does not read {sorted(missing)}: the "
        "field-by-field rebuild drops them. Read each one in the branch, or, when the page "
        "deliberately does not show it, list it with the reason in PAGE_UNREAD "
        "(tests/_page_frames.py)")


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_the_page_reads_only_declared_fields(kind: str) -> None:
    """MUTATIONS: read data.waited in the maintenance branch - red; read data.waited in the
    chat_wait branch - red; a second `else if (data.type === 'history_update') {` branch -
    red (raises)."""
    unreadable = page_unreadable(kind)
    assert not unreadable, (
        f"{_reader_rel(kind)}'s {kind} branch reads the frame in a way whose field cannot be "
        f"named ({unreadable}); read each field by name, and do not alias the frame")
    stray = page_reads(kind) - _declared(kind) - PAGE_EXTRAS
    assert not stray, (
        f"{_reader_rel(kind)}'s {kind} branch reads {sorted(stray)}, which no producer sends; "
        "declare it (VAF_EVENT_FIELDS in vaf/core/agent_events.py, or SERVER_OWN_PAYLOAD_FIELDS "
        "in vaf/harness/ws_protocol.py) and build it, or drop the read")


# The nestings of one object (`<shape>`): the page reads `data.<field>.<key>`. A list's elements
# are read by the helper the page hands each one to (test_the_element_reader_reads_...).
_NESTED_FIELDS = sorted((kind, field) for kind, inner in _NESTED.items()
                        for field, ref in inner.items() if not ref.endswith("[]"))


def test_the_element_reader_reads_every_message_field() -> None:
    """The page hands each element of `history_update.messages` to `historyMessage`
    (web/components/chat/liveView.ts), which rebuilds it field by field: it reads every field
    of `history_message` and no other, the chip reader takes the fields of `history_file`, and
    the image type has the keys of `history_image`. MUTATIONS: delete the `kind:` line of
    historyMessage - red; read `m.extra` there - red; `const mm = m;` there - red; drop
    `toolId` from historyFiles's destructuring - red."""
    shape = _SHAPES["history_message"]
    reads = function_reads(LIVE_VIEW_TS, "export function historyMessage(", "m")
    assert reads == shape, (
        f"historyMessage misses {sorted(shape - reads)} and reads {sorted(reads - shape)}: it "
        "rebuilds a transcript element field by field, so it reads every history_message "
        "field (PAYLOAD_SHAPES in vaf/harness/ws_protocol.py) and no other")
    unreadable = function_unreadable(LIVE_VIEW_TS, "export function historyMessage(", "m")
    assert not unreadable, (
        f"historyMessage reads m in a way whose field cannot be named: {unreadable}")
    branch = _code_text(_branch_of("history_update"))
    assert branch.count("data.messages") == 1, "the history_update branch reads data.messages again"
    assert branch.count("historyMessage(m, idx, Date.now())") == 1, (
        "the history_update branch no longer hands each element to historyMessage")
    files = _code_text(_function_text(LIVE_VIEW_TS, "export function historyFiles("))
    destructured = re.findall(r"const \{([^}]*)\} = f\b", files)
    assert len(destructured) == 1, "anchor lost: historyFiles's destructuring of a file"
    assert {n.strip() for n in destructured[0].split(",")} == _SHAPES["history_file"]
    message_type = _function_text(LIVE_VIEW_TS, "export type HistoryMessage = {")
    images = re.findall(r"\n    images\?: \{([^}]*)\}\[\];", message_type)
    assert len(images) == 1, "anchor lost: HistoryMessage.images"
    assert set(re.findall(r"([A-Za-z_]\w*)\s*:", images[0])) == _SHAPES["history_image"]


def test_every_history_update_carries_messages() -> None:
    """The page reads `(data.messages ?? [])`: a history_update without messages would show an
    empty chat, so every producer sends them. MUTATION: drop "messages" from the new_session
    literal - red."""
    sites, _ = frame_producers("history_update", _NOT_PRODUCERS, builders=_SPREAD_BUILDERS)
    assert len(sites) >= 4, f"anchor lost: the history_update producers {sites}"
    missing = [where for where, keys in sites if "messages" not in keys]
    assert not missing, f"history_update without messages at {missing}"


@pytest.mark.parametrize("kind,field", _NESTED_FIELDS)
def test_the_page_reads_every_nested_field(kind: str, field: str) -> None:
    """MUTATION: delete `data.chatWait?.more` from the history_update branch - red."""
    shape = _SHAPES[_NESTED[kind][field]]
    missing = shape - page_nested_reads(kind, field)
    assert not missing, (
        f"{_reader_rel(kind)}'s {kind} branch does not read {sorted(missing)} of "
        f"data.{field}: the rebuild drops them. Read each one as data.{field}?.<key>")


@pytest.mark.parametrize("kind,field", _NESTED_FIELDS)
def test_the_page_reads_only_nested_fields(kind: str, field: str) -> None:
    """MUTATION: add `const w = data.chatWait;` to the history_update branch - red; read
    data.chatWait.waited_ms there - red."""
    unreadable = page_nested_unreadable(kind, field)
    assert not unreadable, (
        f"{_reader_rel(kind)}'s {kind} branch reads data.{field} in a way whose key cannot "
        f"be named ({unreadable}); read each key as data.{field}?.<key>, and do not alias it")
    stray = page_nested_reads(kind, field) - _SHAPES[_NESTED[kind][field]]
    assert not stray, (
        f"{_reader_rel(kind)}'s {kind} branch reads {sorted(stray)} of data.{field}, which "
        f"its shape {_NESTED[kind][field]} does not declare (PAYLOAD_SHAPES in "
        "vaf/harness/ws_protocol.py); declare and build it, or drop the read")


# The nested scan on its own text: what it reads of `data.chatWait`, and whether it refuses the
# text as unreadable.
_NESTED_SCAN_ROWS = [
    ("p: data.chatWait.position", {"position"}, False),
    ("e: data.chatWait?.eta_ms, m: data?.chatWait.more, p: data.chatWait['position']",
     {"eta_ms", "more", "position"}, False),
    ("// data.chatWait.more", set(), False),
    ("label: 'data.chatWait.more'", set(), False),
    ("x: data.chatWaitLine.position", set(), False),
    # A ternary or a test of the object is no alias.
    ("const n = data.chatWait ? 1 : 0;", set(), False),
    ("const ok = data.chatWait !== null;", set(), False),
    ("const ok = data.chatWait === null;", set(), False),
    # An alias, a computed index, a spread and a destructuring are refused.
    ("const w = data.chatWait; console.log(w.waited_ms);", set(), True),
    ("w = data.chatWait;", set(), True),
    # The alias with a fallback binds the object too.
    ("const w = data.chatWait ?? null; console.log(w.waited_ms);", set(), True),
    ("let w = data.chatWait ?? {};", set(), True),
    ("w = data.chatWait??null;", set(), True),
    ("x: data.chatWait[key]", set(), True),
    ("x: {...data.chatWait}", set(), True),
    ("const { position } = data.chatWait;", set(), True),
    # The object indexed by name is the same object.
    ("w: data['chatWait'].waited_ms", {"waited_ms"}, False),
    ("p: data?.['chatWait']?.position, m: data[\"chatWait\"]['more']", {"position", "more"},
     False),
    ("const n = data['chatWait'] ? 1 : 0;", set(), False),
    ("y: meta.data['chatWait'].y", set(), False),
    ("const w = data['chatWait'];", set(), True),
    ("const w = data['chatWait'] ?? null;", set(), True),
    ("x: {...data['chatWait']}", set(), True),
    ("x: data['chatWait'][key]", set(), True),
]


@pytest.mark.parametrize("text,reads,unreadable", _NESTED_SCAN_ROWS)
def test_the_nested_scan_reads_and_refuses(text: str, reads: set, unreadable: bool) -> None:
    """MUTATIONS: let every `?` through the alias check again (`[\\w$.?\\[!=]`) - the
    fallback rows go red; drop the quoted alternative from `_nested` - the `data['chatWait']`
    rows go red; drop the `(?<=\\.\\.\\.)` spread allowance from `_INDEX_OPEN` - the spread
    row goes red."""
    assert _nested_reads_of(text, "chatWait") == reads
    assert bool(_nested_unreadable_of(text, "chatWait")) is unreadable


@functools.lru_cache(maxsize=1)
def _socket_consumers() -> frozenset:
    """The files that listen on /ws, as the snapshot's generator names them."""
    spec = importlib.util.spec_from_file_location(
        "wire_contract_for_frame_fields", ROOT / "scripts" / "wire_contract.py")
    wire = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wire)
    return frozenset(wire.SOCKET_CONSUMERS)


@pytest.mark.parametrize("kind", sorted(_DECLARED))
def test_each_declared_frame_has_one_reader(kind: str) -> None:
    """A declared type's branch sits in exactly one /ws listener, the one the scan reads
    (`READERS`, else page.tsx): a second reader's reads would be pinned by nothing.
    MUTATION: add a voice_call_wait branch to page.tsx - red."""
    branch = re.compile(re.escape(f"data.type === '{kind}'") + r"\s*\)\s*\{")
    holders = sorted(rel for rel in _socket_consumers()
                     if branch.search((ROOT / rel).read_text(encoding="utf-8")))
    assert holders == [_reader_rel(kind)], (
        f"{kind} is handled in {holders}, expected only in {_reader_rel(kind)}; handle the "
        "frame in one listener, or name its file in READERS (tests/_page_frames.py)")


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


def _param_reads(path: Path, name: str, index: int) -> set:
    """The keys the function `name` of `path` reads from its parameter at `index`,
    `<param>.get("k")` and `<param>["k"]`. Anchored on the function's name, not on a line."""
    rel = path.relative_to(ROOT).as_posix()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = [node for node in ast.walk(tree)
             if isinstance(node, ast.FunctionDef) and node.name == name]
    assert len(found) == 1, f"anchor lost: {rel} {name}"
    func = found[0]
    assert len(func.args.args) > index, f"anchor lost: {rel} {name} has no parameter {index}"
    param = func.args.args[index].arg
    reads = set()
    for node in ast.walk(func):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get" and isinstance(node.func.value, ast.Name)
                and node.func.value.id == param and node.args
                and isinstance(node.args[0], ast.Constant)):
            reads.add(node.args[0].value)
        elif (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name)
              and node.value.id == param):
            assert isinstance(node.slice, ast.Constant), (
                f"{rel} {name} reads a computed key at line {node.lineno}")
            reads.add(node.slice.value)
    return reads


def test_the_terminal_gate_reads_declared_fields() -> None:
    """The terminal's gate screen (both bridges call it) reads the gate's event itself, so a
    renamed field would blank its notes. MUTATION: make it read evt.get("preview") - red."""
    reads = _param_reads(AGENT_BRIDGE, "show_gate_event", 1)
    stray = reads - _declared("gate_required")
    assert not stray, (
        f"vaf/cli/tui_app/agent_bridge.py show_gate_event reads {sorted(stray)}, which no "
        "gate_required producer sends; declare and build the field (VAF_EVENT_FIELDS in "
        "vaf/core/agent_events.py) or stop reading it")
    assert {"gate_id", "tool", "reason", "args_preview"} <= reads, "anchor lost: the gate reads"


def test_the_terminal_history_reads_declared_fields() -> None:
    """The attached terminal reads the history_update frame itself (which chat, its messages,
    whether the server picked it), so a renamed field would leave its switch unanswered.
    MUTATION: make _on_history read frame.get("history") - red."""
    reads = _param_reads(SERVICE_BRIDGE, "_on_history", 1)
    stray = reads - _declared("history_update") - ROUTING_KEYS
    assert not stray, (
        f"vaf/cli/tui_app/service_bridge.py _on_history reads {sorted(stray)}, which no "
        "history_update producer sends; declare and build the field (SERVER_OWN_PAYLOAD_FIELDS "
        "in vaf/harness/ws_protocol.py) or stop reading it")
    assert {"autoLoad", "messages"} <= reads, "anchor lost: the terminal's history reads"


def test_the_terminal_reads_declared_message_fields() -> None:
    """The attached terminal replays a chat's transcript from the history_update elements, and
    the in-process terminal from the framework's stored `Message` objects, through one reader
    (`AgentBridge._transcript_entries`): each field it reads is a history_message field and a
    `Message` field. MUTATION: make it read "text" - red."""
    import dataclasses

    from vaf.core.session import Message

    func = _any_def("vaf/cli/tui_app/agent_bridge.py", "_transcript_entries")
    reads = {node.args[1].value for node in ast.walk(func)
             if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
             and node.func.attr == "_message_field" and len(node.args) > 1
             and isinstance(node.args[1], ast.Constant)}
    assert {"role", "content", "kind", "timestamp"} <= reads, f"anchor lost: {sorted(reads)}"
    fields = {f.name for f in dataclasses.fields(Message)}
    stray = reads - (_SHAPES["history_message"] & fields)
    assert not stray, (
        f"vaf/cli/tui_app/agent_bridge.py _transcript_entries reads {sorted(stray)}, which is "
        "not both a history_message field (PAYLOAD_SHAPES) and a Message field "
        "(vaf/core/session.py); the two lanes hand it one or the other")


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
    "chat_wait": (FLOW_DOC, "- `chat_wait`:"),
    "history_update": (FLOW_DOC, "- `history_update`:"),
    "document_preview_wait": (FLOW_DOC, "- `document_preview_wait` ("),
    "stt_wait": (FLOW_DOC, "- **Speech:** `stt_result`"),
    "voice_call_wait": (FLOW_DOC, "- **Live call (voice agent):**"),
}
# The canonical doc of each declared shape: the row of the frame that nests it.
_SHAPE_DOC_ROWS = {shape: (FLOW_DOC, "- `history_update`:")
                   for shape in ("chat_wait_place", "history_message", "history_image",
                                 "history_file")}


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


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_the_docs_name_every_shape_field(shape: str) -> None:
    """MUTATIONS: delete `more` from the history_update bullet's chatWait passage - red;
    delete `roundAnswer` from it - red."""
    _row_names_every_field(shape, *_SHAPE_DOC_ROWS[shape], fields=_SHAPES[shape])


def _row_text(doc: Path, head: str) -> str:
    """The doc's one row starting `head`: a table row or a line, and for a list bullet (`- `)
    the bullet whole, its head line and the lines after it that start with two spaces."""
    lines = doc.read_text(encoding="utf-8").splitlines()
    starts = [index for index, line in enumerate(lines) if line.startswith(head)]
    rel = doc.relative_to(ROOT).as_posix()
    assert len(starts) == 1, f"{rel}: {len(starts)} rows starting {head!r}, expected exactly one"
    rows = [lines[starts[0]]]
    if head.startswith("- "):
        for line in lines[starts[0] + 1:]:
            if not line.startswith("  "):
                break
            rows.append(line)
    return "\n".join(rows)


def _row_names_every_field(kind: str, doc: Path, head: str, cell=None, fields=None) -> None:
    """The doc's one row starting `head` (a list bullet whole, or, with `cell`, that cell of
    the table row) names every declared field of `kind` (or `fields`) as a whole word."""
    text = _row_text(doc, head)
    if cell is not None:
        text = text.split("|")[cell]
    rel = doc.relative_to(ROOT).as_posix()
    missing = sorted(field for field in (fields if fields is not None else _declared(kind))
                     if not re.search(rf"\b{re.escape(field)}\b", text))
    assert not missing, (
        f"{rel}'s {kind} row misses {missing}; add each field to that row with what it "
        "carries")


def test_embedding_says_which_frames_are_declared() -> None:
    """The port table's closing paragraph names the declared views and events, all ten views
    among them; the interactive browser's row names every field it sends.
    MUTATIONS: restore "Three other events" - red; restore "The tenth,
    `browser_interactive_state`, is not declared yet" - red."""
    text = EMBEDDING_DOC.read_text(encoding="utf-8")
    fix = ("; docs/EMBEDDING.md's paragraph after the port table must name the declared views "
           "and the declared events (vaf.core.agent_events.VAF_EVENT_FIELDS)")
    for stale in ("For six of them", "the other four views", "For eight of them",
                  "The other two views", "Three other events", "For nine of them", "The tenth",
                  "is not declared yet"):
        assert stale not in text, f"stale count {stale!r}" + fix
    assert "vaf.core.agent_events.VAF_EVENT_FIELDS" in text, "no VAF_EVENT_FIELDS" + fix
    head = "The ten live views (`vaf.core.progress.VAF_LIVE_VIEW_TYPES`)"
    assert text.count(head) == 1, "anchor lost: the paragraph after the port table" + fix
    paragraph = text[text.index(head):].split("\n\n", 1)[0]
    assert "For all ten of them" in paragraph, "the paragraph does not say all ten views" + fix
    assert "`browser_interactive_state`" in paragraph, (
        "the paragraph does not name the interactive browser's view" + fix)
    assert "Eight other events" in text, "the declared events are not counted as eight" + fix
    rows = [line for line in text.splitlines()
            if line.startswith("| `browser_interactive_state` |")]
    assert len(rows) == 1 and re.search(r"\bresumable\b", rows[0]), (
        f"{rows}: docs/EMBEDDING.md needs one browser_interactive_state row that names "
        "`resumable` (vaf/core/browser_interactive.py sends it)")
