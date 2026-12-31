# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The /ws protocol's registry (vaf/harness/ws_protocol.py) tied to the code and the docs.

The registry declares; scripts/wire_contract.py's extractors measure; these tests tie them:
the client types are what the handler dispatches on, the server types hold every sender, every
error frame carries a registered code, and the framework's event vocabulary
(`vaf.UI_EVENT_TYPES`) is the one the web listener maps and EMBEDDING.md tabulates. The gate
`read_command` is checked against an independent reference over seeded random frames.
"""
import ast
import importlib.util
import json
import random
import re
import sys
from pathlib import Path

import pytest

import vaf
from vaf.core import agent_events
from vaf.core.progress import VAF_LIVE_VIEW_TYPES
from vaf.harness import ws_protocol
from vaf.harness.ws_protocol import (CLIENT_TYPES, ERROR_CODES, NOT_ON_THE_WIRE,
                                     PORT_FRAME_TYPES, SERVER_OWN_TYPES, SERVER_TYPES,
                                     error_frame, read_command)

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "vaf" / "harness" / "web_server.py"
EMBEDDING = ROOT / "docs" / "EMBEDDING.md"
FLOW = ROOT / "docs" / "web-ui" / "WEBUI_WEBSOCKET_FLOW.md"
WEB_UI = ROOT / "docs" / "web-ui" / "WEB_UI.md"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wire = _load("wire_contract_for_registry", ROOT / "scripts" / "wire_contract.py")


def _python_trees():
    for path in wire._python_files(ROOT):
        yield path, ast.parse(path.read_bytes())


def _callee(node) -> str:
    func = node.func
    return getattr(func, "attr", None) or getattr(func, "id", None) or ""


# ── the framework's vocabulary ──────────────────────────────────────────────

THE_VOCABULARY = frozenset({
    "tool_update", "context_status", "context_checkpoint", "real_context_payload",
    "cross_chat_hints", "file_created", "document_ready", "inbox_changed", "rooms_changed",
    "calendar_changed", "app_room_changed", "notification", "speaker_confirm_pending",
    "rag_results", "memory_learning", "session_unread", "outbound_held", "subagent_output",
    "new_log", "coder_state", "research_state", "document_state", "librarian_state",
    "browser_state", "learn_state", "subagent_update", "browser_frame_update",
    "browser_step_update", "browser_interactive_state", "agent_message_update",
    "agent_message_append", "clear_last_assistant", "message_complete", "stats", "model_state",
    "status_update", "workflow_start", "workflow_update", "workflow_output_stream",
    "workflow_done", "workflow_created", "workflows_list", "sidebar_documents_set",
    "editor_apply_edit", "cursor_animation", "subagent_output_stream", "model_download_progress",
    "model_download_done", "turn_left_queue", "coder_output"})


def test_ui_event_types_on_the_facade():
    """The facade serves the core's set itself, the 50 names pinned literally, both routing
    classes inside it. MUTATION: drop one name from the core set - red; build the facade name
    as a copy (`frozenset(agent_events.UI_EVENT_TYPES)`) - red."""
    assert vaf.UI_EVENT_TYPES is agent_events.UI_EVENT_TYPES
    assert isinstance(vaf.UI_EVENT_TYPES, frozenset)
    assert vaf.UI_EVENT_TYPES == THE_VOCABULARY
    assert len(THE_VOCABULARY) == 50
    assert VAF_LIVE_VIEW_TYPES | agent_events.CHANGE_SIGNALS <= vaf.UI_EVENT_TYPES
    assert "UI_EVENT_TYPES" in vaf.__all__
    # The architecture's facade list names it too. MUTATION: drop it from ARCHITECTURE.md.
    architecture = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
    assert architecture.count("vaf.UI_EVENT_TYPES") >= 2


def test_every_literal_publisher_type_is_in_the_vocabulary():
    """Every type a VAF module publishes by name is in the set a UI's switch reads.
    MUTATION: add `publish(None, "xyz_state", {})` to a module in vaf/ - red."""
    where = {"publish": (1, "event_type"), "publish_declared": (0, "event_type"),
             "announce_to_account": (1, "event_type"), "announce_change": (1, "signal"),
             "StatePublisher": (0, "msg_type")}
    found = {}
    for path, tree in _python_trees():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or _callee(node) not in where:
                continue
            index, keyword = where[_callee(node)]
            arg = node.args[index] if len(node.args) > index else next(
                (k.value for k in node.keywords if k.arg == keyword), None)
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.setdefault(arg.value, []).append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
    assert len(found) >= 40, f"the scan found too little to mean anything: {sorted(found)}"
    outside = {name: sites for name, sites in found.items() if name not in vaf.UI_EVENT_TYPES}
    assert not outside, (f"published but not in vaf.UI_EVENT_TYPES: {outside}; add the type "
                         "to vaf/core/agent_events.py and to the table in docs/EMBEDDING.md")


def _embedding_table_rows():
    text = EMBEDDING.read_text(encoding="utf-8")
    start = text.index("**What arrives.**")
    end = text.index("The type and field names are the web socket's own", start)
    rows = []
    for line in text[start:end].splitlines():
        match = re.match(r"\|\s*`([a-z_]+)`\s*\|", line)
        if match:
            rows.append(match.group(1))
    return text, text[start:end], rows


def test_embedding_table_is_the_vocabulary():
    """The table a stranger reads names exactly the set they can import, once each, and no
    spelled-out count that the next type would make false. MUTATION: delete the `learn_state`
    row - red; write "forty-nine" back - red."""
    text, section, rows = _embedding_table_rows()
    assert len(rows) == len(set(rows)), sorted(r for r in rows if rows.count(r) > 1)
    assert set(rows) == vaf.UI_EVENT_TYPES
    assert "vaf.UI_EVENT_TYPES" in section
    assert not re.search(r"\b(forty-nine|49)\s+(UI\s+)?events?\b", text, re.IGNORECASE)


# ── the client's side ───────────────────────────────────────────────────────

def test_client_types_are_what_the_handler_dispatches():
    """The registry and the handler's if/elif chain name the same types: a handler without a
    registration is unreachable behind the gate, a registration without a handler would be
    accepted and dropped. MUTATION: add `elif type == "ping_x":` to the handler without
    registering it - red; remove `room_say` from CLIENT_TYPES - red."""
    measured = set(wire.extract_client_to_server(ROOT))
    assert len(measured) >= 100
    assert CLIENT_TYPES == measured, (
        f"registered, not dispatched: {sorted(CLIENT_TYPES - measured)}; "
        f"dispatched, not registered: {sorted(measured - CLIENT_TYPES)}")


def test_every_type_the_ui_sends_is_registered():
    sent = wire.extract_literal_sends(ROOT)
    assert "get_sessions" in sent
    assert set(sent) <= CLIENT_TYPES, sorted(set(sent) - CLIENT_TYPES)


# ── the server's side ───────────────────────────────────────────────────────

# The calls that hand a frame to a browser (or to the server's own push lane).
_SINKS = re.compile(r"^(push_update\w*|_push_session_update|broadcast\w*|send_json|record_live|"
                    r"notify_user_signal|_http_fallback_push)$")


def _frame_literals(node):
    """The literal `type` values of the dicts among a call's arguments."""
    out = set()
    for arg in list(node.args) + [k.value for k in node.keywords]:
        if not isinstance(arg, ast.Dict):
            continue
        for key, value in zip(arg.keys, arg.values):
            if isinstance(key, ast.Constant) and key.value == "type":
                for branch in ((value.body, value.orelse) if isinstance(value, ast.IfExp) else (value,)):
                    if isinstance(branch, ast.Constant) and isinstance(branch.value, str):
                        out.add(branch.value)
    return out


def sink_frame_types():
    found = {}
    for path, tree in _python_trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _SINKS.match(_callee(node)):
                for name in _frame_literals(node):
                    found.setdefault(name, []).append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
    return found


# The one helper of web_server.py that builds a frame from a type name handed to it
# (`{"type": kind, ...}`): the attachment index's progress.
_FRAME_BUILDERS = frozenset({"_notify_attachment_index"})


def frame_built_types():
    """The types some code in vaf/ builds a frame of: a dict with a literal `"type"` (both
    branches of a conditional value), or a literal argument of a frame builder. The registry
    is left out: it declares and builds nothing. A string that merely equals a type name
    (`"config"` is a word many modules use) is no frame."""
    built = set()
    for path, tree in _python_trees():
        if path.relative_to(ROOT).as_posix() == wire.REGISTRY_FILE:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and key.value == "type":
                        for branch in ((value.body, value.orelse) if isinstance(value, ast.IfExp)
                                       else (value,)):
                            if isinstance(branch, ast.Constant) and isinstance(branch.value, str):
                                built.add(branch.value)
            elif isinstance(node, ast.Call) and _callee(node) in _FRAME_BUILDERS:
                built.update(arg.value for arg in node.args
                             if isinstance(arg, ast.Constant) and isinstance(arg.value, str))
    return built


def test_server_types_cover_every_sender():
    """Three sources, each must be inside SERVER_TYPES: the types the web UI's listeners
    handle that some code in vaf/ builds a frame of, every `{"type": ...}` literal of the two
    web modules, and every literal frame type at a web sink call anywhere in vaf/. No listener
    handles a type nothing sends. MUTATION: remove `chat_wait` from SERVER_OWN_TYPES - red;
    restore the page's `config` branch - red."""
    consumed = set(wire.extract_consumed(ROOT))
    built = frame_built_types()
    handled = consumed & built
    literals = set(wire.extract_web_module_literals(ROOT))
    sinks = sink_frame_types()
    assert len(sinks) >= 80, f"the sink scan found too little: {sorted(sinks)}"
    assert handled <= SERVER_TYPES, sorted(handled - SERVER_TYPES)
    assert literals <= SERVER_TYPES, sorted(literals - SERVER_TYPES)
    unregistered = {name: sites for name, sites in sinks.items() if name not in SERVER_TYPES}
    assert not unregistered, f"sent to a browser but not registered: {unregistered}"
    unsent = consumed - built - vaf.UI_EVENT_TYPES
    assert unsent == set(), sorted(unsent)


def test_no_dead_server_type():
    """Every own type is a frame some code in vaf/ builds (a dict literal or a frame
    builder's argument), so the table holds no type nothing sends; a string that only equals
    the name does not count. MUTATION: add "never_sent" to SERVER_OWN_TYPES - red; add
    "config" back (the page handles it, nothing sends it) - red."""
    built = frame_built_types()
    assert SERVER_OWN_TYPES <= built, sorted(SERVER_OWN_TYPES - built)


def test_own_and_port_types_are_disjoint():
    """A port event is the framework's: the registry derives it, never declares it again.
    MUTATION: add "tool_update" to SERVER_OWN_TYPES - red."""
    assert not SERVER_OWN_TYPES & vaf.UI_EVENT_TYPES, sorted(SERVER_OWN_TYPES & vaf.UI_EVENT_TYPES)
    assert NOT_ON_THE_WIRE == frozenset({"coder_output"})
    assert PORT_FRAME_TYPES == vaf.UI_EVENT_TYPES - NOT_ON_THE_WIRE
    assert SERVER_TYPES == PORT_FRAME_TYPES | SERVER_OWN_TYPES
    assert "turn_left_queue" in PORT_FRAME_TYPES and "coder_output" not in SERVER_TYPES
    assert ws_protocol.PROTOCOL_VERSION == 1


def test_payload_fields_are_the_frameworks():
    """The registry's declared payload fields are the union of the framework's live views and
    events and the server's own frames, each value its declaration's own set, and name only
    types the server sends. MUTATION: copy a value with frozenset(...) in the union - red."""
    from vaf.core.agent_events import VAF_EVENT_FIELDS
    from vaf.core.progress import VAF_LIVE_VIEW_FIELDS

    sources = (VAF_LIVE_VIEW_FIELDS, VAF_EVENT_FIELDS, ws_protocol.SERVER_OWN_PAYLOAD_FIELDS)
    assert sorted(ws_protocol.PAYLOAD_FIELDS) == sorted(k for source in sources for k in source)
    for source in sources:
        for kind, fields in source.items():
            assert ws_protocol.PAYLOAD_FIELDS[kind] is fields, kind
    assert set(ws_protocol.SERVER_OWN_PAYLOAD_FIELDS) <= SERVER_OWN_TYPES
    assert set(ws_protocol.PAYLOAD_FIELDS) <= SERVER_TYPES


# ── a chat page's own frames ────────────────────────────────────────────────

# What a chat page handles; the first five are declared beside VAF's own page.
CHAT_PAGE_FRAMES = {
    "history_update", "chat_queued", "chat_wait", "turn_left_queue", "gate_required",
    "auth_state", "session_list", "live_replay", "agent_message_update", "agent_message_append",
    "clear_last_assistant", "tool_update", "message_complete", "generation_stopped",
    "gate_decision", "gate_expired", "session_unread", "error", "file_created"}
_DECISIONS = "'allow_always'|'allow_chat'|'allow_once'|'cancel'"


def test_every_frame_of_a_chat_page_is_declared_once():
    """In one table each, for registered types only, in the grammar the snapshot reads; a row of
    the chat list by its shape. MUTATIONS: add `chat_queued` to CHAT_FRAME_FIELD_TYPES - red;
    delete `gate_expired` from it - red; write `str?` for one of its fields - red."""
    chat, declared = ws_protocol.CHAT_FRAME_FIELD_TYPES, ws_protocol.PAYLOAD_FIELD_TYPES
    assert not set(chat) & set(declared), sorted(set(chat) & set(declared))
    assert set(chat) | (CHAT_PAGE_FRAMES & set(declared)) == CHAT_PAGE_FRAMES
    assert set(chat) <= SERVER_TYPES and set(ws_protocol.CLIENT_FIELD_TYPES) <= CLIENT_TYPES
    shapes = ws_protocol.CHAT_SHAPE_TYPES
    assert not set(shapes) & set(ws_protocol.PAYLOAD_SHAPE_TYPES)
    referenced = set()
    for table in (chat, shapes, ws_protocol.CLIENT_FIELD_TYPES):
        for owner, types in table.items():
            for field, token in types.items():
                name = token.removesuffix("[]")
                if name in shapes:
                    referenced.add(name)
                else:
                    wire.value_type_ts(owner, field, token)       # raises for a wrong form
    assert referenced == set(shapes)
    assert not any(ws_protocol.ROUTING_KEYS & set(types) for types in chat.values())


def test_the_answers_to_a_question_are_the_trust_modules():
    """MUTATIONS: a fifth word in the table; drop `cancel` from it - red."""
    from typing import get_args

    from vaf.core.bounded_run import STOPPED_PREFIX, TIMEOUT_PREFIX
    from vaf.core.tool_dispatch import abort_kind
    from vaf.core.trust import Decision
    words = "|".join(sorted(f"'{word}'" for word in get_args(Decision)))
    assert words == _DECISIONS
    assert ws_protocol.CLIENT_FIELD_TYPES["gate_response"]["decision"] == words
    assert ws_protocol.CHAT_FRAME_FIELD_TYPES["gate_decision"]["decision"] == words
    aborted = "|".join(sorted(f"'{abort_kind(p)}'" for p in (STOPPED_PREFIX, TIMEOUT_PREFIX)))
    assert ws_protocol.CHAT_FRAME_FIELD_TYPES["tool_update"]["aborted"] == aborted


def _client_reads() -> dict:
    """Client type -> the keys the handler reads of its frame: `cmd.get(...)` and `cmd[...]`
    (and its alias `data`) in the branch, and in `_chat_fields` where the branch calls it."""
    tree = ast.parse(SERVER.read_bytes())
    functions = {node.name: node for node in ast.walk(tree)
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def _keys(nodes):
        found = set()
        for node in nodes:
            for inner in ast.walk(node):
                target = key = None
                if (isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute)
                        and inner.func.attr == "get" and inner.args):
                    target, key = inner.func.value, inner.args[0]
                elif isinstance(inner, ast.Subscript):
                    target, key = inner.value, inner.slice
                if (isinstance(target, ast.Name) and target.id in ("cmd", "data")
                        and isinstance(key, ast.Constant)):
                    found.add(key.value)
                if (isinstance(inner, ast.Call) and _callee(inner) == "_chat_fields"):
                    found |= _keys(functions["_chat_fields"].body)
        return found

    reads = {}
    for node in ast.walk(functions["websocket_endpoint"]):
        if (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
                and isinstance(node.test.left, ast.Name) and node.test.left.id == "type"
                and isinstance(node.test.ops[0], ast.Eq)):
            reads[node.test.comparators[0].value] = _keys(node.body)
    return reads


def test_the_client_fields_are_what_the_handler_reads():
    """MUTATIONS: read `cmd.get("sid")` in the load_session branch - red; read a new key in
    `_chat_fields` - red; take `scope` out of the table - red."""
    reads = _client_reads()
    for kind, types in ws_protocol.CLIENT_FIELD_TYPES.items():
        assert reads[kind] == set(types), (kind, sorted(reads[kind] ^ set(types)))


def test_a_row_of_the_chat_list_is_declared():
    """A chat, a room, an invitation and the Veyllo App room, as the list sends them: the six
    keys on every row, every key declared, every value of its type. MUTATIONS: a new key in
    `session_list_payload` - red; `messageCount` as text there - red."""
    from _value_types import conformance_problems, undeclared_keys

    from vaf.core.session import session_list_payload
    room = {"kind": "room", "id": "room:r1", "name": "Plans", "updated_at": "", "message_count": 3,
            "room_id": "r1", "room_kind": "team", "role": "member", "unread": 1, "members": 2}
    rows = session_list_payload([
        {"id": "web-1", "name": "New Chat", "updated_at": "2026-01-01T10:00:00", "message_count": 0},
        {"id": "web-2", "name": "Tea", "updated_at": "2026-01-01T10:00:00", "message_count": 4,
         "metadata": {"source": "telegram"}},
        room, {**room, "invited": True, "invited_by": "Alice", "expires_at": 5},
        {"kind": "app_room", "id": "app:veyllo_app", "name": "Veyllo App", "updated_at": "",
         "message_count": 1, "app_room": {"devices": 1, "connected": True}}])
    frame = {"type": "session_list", "sessions": rows}
    assert undeclared_keys(frame) == [] and conformance_problems(frame) == []
    assert set(rows[0]) == ws_protocol.CHAT_SHAPE_REQUIRED["session_row"]
    assert set().union(*rows) == set(ws_protocol.CHAT_SHAPE_TYPES["session_row"])


def test_an_error_frame_holds_declared_fields_only():
    """MUTATION: `error_frame(..., retry=1)` at one site - red."""
    allowed = set(ws_protocol.CHAT_FRAME_FIELD_TYPES["error"]) | ws_protocol.ROUTING_KEYS
    calls, _ = _error_sites()
    seen = {keyword.arg for call in calls for keyword in call.keywords}
    assert "client_id" in seen and seen <= allowed, sorted(seen - allowed)


# ── error frames ────────────────────────────────────────────────────────────

def _error_sites():
    tree = ast.parse(SERVER.read_bytes())
    calls, literals = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _callee(node) == "error_frame":
            calls.append(node)
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if (isinstance(key, ast.Constant) and key.value == "type"
                        and isinstance(value, ast.Constant) and value.value == "error"):
                    literals.append(node.lineno)
    return calls, literals


def test_error_frames_carry_a_registered_code():
    """Every error frame of the server is built by `error_frame` with a literal registered
    code, so a client can decide by the code. MUTATION: turn one site back into a dict literal
    - red; write a site's code as "access_denid" - red."""
    calls, literals = _error_sites()
    assert not literals, f"web_server.py builds error frames by hand at lines {literals}"
    assert len(calls) >= 26
    for call in calls:
        code = call.args[0] if call.args else None
        assert isinstance(code, ast.Constant) and isinstance(code.value, str), (
            f"web_server.py:{call.lineno}: the code must be a literal")
        assert code.value in ERROR_CODES, f"web_server.py:{call.lineno}: {code.value!r}"
        assert len(call.args) >= 2, f"web_server.py:{call.lineno}: no message"
    used = {call.args[0].value for call in calls} | _answer_codes_used()
    # Every code but the gate's two (sent through refusal_frame) has a site here, in an error
    # frame or an answer frame. MUTATION: register a code nobody sends - red.
    assert used == set(ERROR_CODES) - {"unknown_type", "bad_frame"}, sorted(
        used ^ (set(ERROR_CODES) - {"unknown_type", "bad_frame"}))


def test_the_registry_holds_the_nineteen_codes():
    """One table for error frames and answer frames, each code with its meaning. MUTATION: drop
    `blocked` from ERROR_CODES - red (here, and in the doc table test)."""
    assert set(ERROR_CODES) == {
        "access_denied", "room_rate", "room_failed", "room_files_left", "room_refused", "app_not_paired",
        "invitation_closed", "unknown_account", "own_account", "unknown_type", "bad_frame",
        "admin_required", "invalid_command", "not_found", "conflict", "busy", "old_copy_left",
        "unavailable", "blocked", "failed"}
    assert all(isinstance(m, str) and m.strip() and "\n" not in m for m in ERROR_CODES.values())


def test_error_frames_name_their_command():
    """Every error frame of the server names the client type it answers, the dispatched
    `type` itself, so a client with several requests in flight knows which one was refused.
    MUTATION: drop `command=type` at one site - red; write `command="chat"` - red."""
    calls, _ = _error_sites()
    assert len(calls) >= 34
    for call in calls:
        command = [k.value for k in call.keywords if k.arg == "command"]
        assert len(command) == 1, f"web_server.py:{call.lineno}: no command="
        assert isinstance(command[0], ast.Name) and command[0].id == "type", (
            f"web_server.py:{call.lineno}: command must be the dispatched type")


# ── answer frames ───────────────────────────────────────────────────────────

def _parents(tree):
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    return parents


def _enclosing_function(node, parents):
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return node
    return None


def _binds(target, name):
    return any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(target))


def _name_bindings(function, name):
    """Every value bound to `name` in `function`: `(node, value)` for a plain or tuple
    assignment, value None for any form that hides it (augmented, annotated, walrus, a loop
    or `with` target), so the caller refuses those."""
    out = []
    for node in ast.walk(function):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    out.append((node, node.value))
                elif isinstance(target, (ast.Tuple, ast.List)):
                    for index, element in enumerate(target.elts):
                        if isinstance(element, ast.Name) and element.id == name:
                            value = node.value
                            ok = (isinstance(value, (ast.Tuple, ast.List))
                                  and len(value.elts) == len(target.elts))
                            out.append((node, value.elts[index] if ok else None))
                        elif not isinstance(element, ast.Name) and _binds(element, name):
                            out.append((node, None))
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)) and _binds(node.target, name):
            out.append((node, None))
        elif isinstance(node, ast.NamedExpr) and node.target.id == name:
            out.append((node, None))
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)) and _binds(node.target, name):
            out.append((node, None))
        elif isinstance(node, (ast.With, ast.AsyncWith)) and any(
                item.optional_vars is not None and _binds(item.optional_vars, name)
                for item in node.items):
            out.append((node, None))
    return out


# The one helper an answer frame may call for its code: it maps a caught exception to a code
# (`_answer_code` in web_server.py), and every return of it must be a registered literal.
_CODE_HELPER = "_answer_code"


def _helper_returns():
    """The values `_answer_code` returns, as AST nodes (empty when it is missing)."""
    tree = ast.parse(SERVER.read_bytes())
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == _CODE_HELPER:
            return [n.value for n in ast.walk(node) if isinstance(n, ast.Return)]
    return []


def _code_problem(value, function, allow_none=True):
    """Why `value` is no valid `code`, or None: a registered literal, `None`, a conditional of
    those, a name every binding of which in the enclosing function is a literal of them, or a
    call of `_answer_code` with one argument, every return of which is a registered literal."""
    if isinstance(value, ast.Call) and getattr(value.func, "id", None) == _CODE_HELPER:
        if len(value.args) != 1 or value.keywords:
            return f"{_CODE_HELPER} takes the caught exception alone"
        returns = _helper_returns()
        if not returns:
            return f"{_CODE_HELPER} is missing or returns nothing"
        for ret in returns:
            if not (isinstance(ret, ast.Constant) and isinstance(ret.value, str)
                    and ret.value in ERROR_CODES):
                return f"{_CODE_HELPER} returns {ast.unparse(ret) if ret else 'None'}, not a registered literal"
        return None
    if isinstance(value, ast.Constant):
        if value.value is None:
            return None if allow_none else "None beside an error text that is always set"
        if isinstance(value.value, str) and value.value in ERROR_CODES:
            return None
        return f"unregistered code {value.value!r}"
    if isinstance(value, ast.IfExp):
        return _code_problem(value.body, function) or _code_problem(value.orelse, function)
    if isinstance(value, ast.Name):
        bindings = _name_bindings(function, value.id)
        if not bindings:
            return f"`{value.id}` is never bound"
        for node, bound in bindings:
            if bound is None:
                return f"`{value.id}` is bound by a {type(node).__name__} at line {node.lineno}"
            if not isinstance(bound, ast.Constant):
                return f"`{value.id}` at line {node.lineno}: not a literal"
            problem = _code_problem(bound, function)
            if problem:
                return f"`{value.id}` at line {node.lineno}: {problem}"
        return None
    return f"not a literal, a conditional or a name: {ast.unparse(value)}"


def _answer_sites():
    """`(dict node, type, error value, code value or None, enclosing function)` for every
    dict of web_server.py with a literal type other than `error` and an `error` that is not
    the constant None."""
    tree = ast.parse(SERVER.read_bytes())
    parents = _parents(tree)
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        keys = {k.value: v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant)}
        kind, error = keys.get("type"), keys.get("error")
        if not (isinstance(kind, ast.Constant) and isinstance(kind.value, str)) or kind.value == "error":
            continue
        if error is None or (isinstance(error, ast.Constant) and error.value is None):
            continue
        out.append((node, kind.value, error, keys.get("code"), _enclosing_function(node, parents)))
    return out


def _literal_codes(value, function):
    if isinstance(value, ast.Call) and getattr(value.func, "id", None) == _CODE_HELPER:
        return {r.value for r in _helper_returns() if isinstance(r, ast.Constant)}
    if isinstance(value, ast.Constant):
        return {value.value} if isinstance(value.value, str) else set()
    if isinstance(value, ast.IfExp):
        return _literal_codes(value.body, function) | _literal_codes(value.orelse, function)
    if isinstance(value, ast.Name):
        return set().union(*(_literal_codes(bound, function)
                             for _, bound in _name_bindings(function, value.id) if bound is not None))
    return set()


def _answer_codes_used():
    used = set()
    for _, _, _, code, function in _answer_sites():
        if code is not None:
            used |= _literal_codes(code, function)
    return used


def test_answer_frames_carry_a_registered_code():
    """Every answer frame of the server that carries an `error` text carries a `code` a client
    can decide by: a registered literal, None, a conditional of those, or a name bound only to
    those. MUTATION: delete one site's `code` - red; write `"code": "faild"` - red; bind
    `refusal_code` once to a computed string - red; a bare None beside a literal text - red."""
    sites = _answer_sites()
    assert len(sites) >= 114, f"the scan found too little: {len(sites)}"
    problems = []
    for node, kind, error, code, function in sites:
        if code is None:
            problems.append(f"web_server.py:{node.lineno} {kind}: no code beside its error")
            continue
        literal_text = isinstance(error, (ast.Constant, ast.JoinedStr))
        problem = _code_problem(code, function, allow_none=not literal_text)
        if problem:
            problems.append(f"web_server.py:{node.lineno} {kind}: {problem}")
    assert not problems, "\n".join(problems)


def _codes_by_site():
    out = {}
    for _, kind, error, code, _ in _answer_sites():
        out.setdefault((kind, ast.unparse(error)), []).append(ast.unparse(code) if code else None)
    return out


def test_answer_codes_by_site():
    """The meaning of a code is pinned at named sites, so a code that is merely registered is
    not enough. MUTATION: give the scan block of a skill `failed` - red; give the success path
    of `model_download_done` a bare `"failed"` - red; answer an `already decided` handoff
    `not_found` - red."""
    sites = _codes_by_site()
    expect = {
        ("custom_tool_error", "'Admin permission required to create tools.'"): "'admin_required'",
        ("trusted_source_updated", "'Category name already exists'"): "'conflict'",
        ("trusted_source_updated", "'name and url required'"): "'invalid_command'",
        ("trusted_source_updated", "'This is not a web address.'"): "'invalid_command'",
        ("trusted_source_updated",
         "'Admin permission required to change trusted sources.'"): "'admin_required'",
        ("stt_error", "'STT is disabled in settings'"): "'unavailable'",
        ("stt_error", "str(busy)"): "'busy'",
        ("skill_error", "_fmt_findings(_scan)"): "'blocked'",
        ("skill_error", "str(_blk)"): "'blocked'",
        ("voice_call_error", "'session_not_owned'"): "'access_denied'",
        ("voice_call_error", "'no_call'"): "'not_found'",
        ("voice_call_error", "'busy'"): "'busy'",
        ("update_automation_result", "'Automation not found'"): "'not_found'",
        ("create_automation_result", "'No account on this connection'"): "'access_denied'",
        ("model_download_done", "'Admin permission required to download models.'"): "'admin_required'",
        ("model_download_done", "err"): "None if success else 'failed'",
        # A settings save the file refused, beside the one the key ring refused.
        ("config_saved", "f'Settings not saved: {describe_error(e)}'"): "'failed'",
        ("thinking_workspace_handoff_result", "refusal"): "refusal_code",
        # A busy voice model answers `busy`; a turn that produced nothing, `failed`.
        ("voice_call_error", "_outcome.error"): "'busy' if _outcome.error == 'busy_local' else 'failed'",
        # The catch-alls that hold the handlers' own refusals, and the automation ones (a busy
        # store), read the exception's class.
        ("workflow_error", "describe_error(e)"): None,
        ("update_automation_result", "describe_error(e)"): "_answer_code(e)",
        ("create_automation_result", "describe_error(e)"): "_answer_code(e)",
        ("automation_todos_list", "describe_error(e)"): "_answer_code(e)",
    }
    for site, code in expect.items():
        assert site in sites, site
        if code is not None:
            assert set(sites[site]) == {code}, (site, sites[site])
    assert sites[("workflow_error", "describe_error(e)")] == 3 * ["_answer_code(e)"]
    assert sites[("custom_tool_error", "describe_error(e)")].count("_answer_code(e)") == 1
    assert sorted(sites[("skill_error", "describe_error(e)")]).count("_answer_code(e)") == 2
    # The handoff's refusal and its code are bound together, each pair in both decisions.
    tree = ast.parse(SERVER.read_bytes())
    pairs = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Tuple):
            names = [getattr(e, "id", None) for e in node.targets[0].elts]
            if "refusal_code" in names and isinstance(node.value, ast.Tuple):
                values = dict(zip(names, (getattr(v, "value", None) for v in node.value.elts)))
                pairs.append((values["refusal"], values["refusal_code"]))
    assert sorted(pairs) == sorted(2 * [
        ("handoff not found", "not_found"), ("handoff already decided", "conflict"),
        ("handoff is being decided", "busy"), ("handoff decision not saved", "failed")])
    # How many sites carry which code: a moved site shows here first.
    counts = {}
    for _, _, _, code, _ in _answer_sites():
        if isinstance(code, ast.Constant):
            counts[code.value] = counts.get(code.value, 0) + 1
    assert counts == {"admin_required": 19, "invalid_command": 24, "not_found": 7, "conflict": 4,
                      "busy": 2, "unavailable": 4, "blocked": 2, "access_denied": 2,
                      "failed": 34}, counts
    helper = sum(1 for _, _, _, code, _ in _answer_sites()
                 if isinstance(code, ast.Call) and getattr(code.func, "id", None) == _CODE_HELPER)
    assert helper == 17, helper


def test_the_answer_code_of_a_caught_exception():
    """The handlers' own refusals keep their meaning through the catch-all: a missing field is
    `invalid_command`, a taken id `conflict`, a missing one `not_found`, a path that names no
    single entry `invalid_command`, a busy automation store `busy`; the rest stays `failed`.
    MUTATION: answer CommandConflict `failed` - red; drop the AutomationStoreBusy branch - red;
    return a computed string from the helper - red (the guard)."""
    from vaf import PathEscape
    from vaf.core.automation import AutomationStoreBusy
    from vaf.harness import web_server as ws
    assert ws._answer_code(ws.InvalidCommand("name is required")) == "invalid_command"
    assert ws._answer_code(ws.CommandConflict("taken")) == "conflict"
    assert ws._answer_code(ws.CommandTargetMissing("gone")) == "not_found"
    assert ws._answer_code(PathEscape("a/b")) == "invalid_command"
    # A PathEscape too, but the server's: a link swapped or a folder renamed after the check.
    # MUTATION: drop the FolderMoved branch - red.
    from vaf.core.path_jail import FolderMoved
    assert ws._answer_code(FolderMoved("its folder is /x, not /y")) == "failed"
    assert ws._answer_code(AutomationStoreBusy("automation store is busy")) == "busy"
    assert ws._answer_code(OSError("automation store could not be locked")) == "failed"
    assert ws._answer_code(ValueError("from a library")) == "failed"
    assert ws._answer_code(RuntimeError("boom")) == "failed"
    # A ValueError still, so a caller that catches ValueError keeps catching them, and the
    # text a client is shown is the same as before the class had a name of its own.
    assert issubclass(ws.CommandRefused, ValueError)
    from vaf import describe_error
    assert describe_error(ws.InvalidCommand("name is required")) == "name is required"
    for cls in (ws.InvalidCommand, ws.CommandConflict, ws.CommandTargetMissing):
        assert issubclass(cls, ws.CommandRefused)


def test_the_handler_raises_no_bare_value_error():
    """Inside the /ws handler a refusal is raised as one of the refusal classes, so its
    catch-all can answer the right code; a bare ValueError would answer `failed`. MUTATION:
    raise `ValueError("name is required")` again - red."""
    tree = ast.parse(SERVER.read_bytes())
    endpoint = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
                    and n.name == "websocket_endpoint")
    bare = [n.lineno for n in ast.walk(endpoint) if isinstance(n, ast.Raise)
            and isinstance(n.exc, ast.Call) and getattr(n.exc.func, "id", None) == "ValueError"]
    assert bare == [], f"web_server.py raises a bare ValueError at lines {bare}"
    raised = {getattr(n.exc.func, "id", None) for n in ast.walk(endpoint)
              if isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call)}
    assert {"InvalidCommand", "CommandConflict", "CommandTargetMissing"} <= raised


def test_the_messages_stayed_the_same():
    """The code was added beside the text; the text a client may show is unchanged.
    MUTATION: reword one message - red."""
    calls, _ = _error_sites()
    texts = {}
    for call in calls:
        message = call.args[1]
        if isinstance(message, ast.Constant):
            texts.setdefault(call.args[0].value, set()).add(message.value)
    assert texts["access_denied"] == {"Access denied"}
    assert texts["room_failed"] == {"Room could not be opened", "Room action failed",
                                    "The Veyllo App room could not be opened"}
    assert texts["app_not_paired"] == {"No Veyllo App is paired"}
    assert texts["invitation_closed"] == {"There is no open invitation for you here",
                                          "That invitation is not open any more"}
    assert texts["own_account"] == {"That is your own account"}


def test_the_room_rate_refusal_keeps_its_shape():
    """MUTATION: drop `client_id` from the room_rate site - red."""
    calls, _ = _error_sites()
    rate = [c for c in calls if c.args[0].value == "room_rate"]
    assert len(rate) == 1
    assert sorted(k.arg for k in rate[0].keywords) == ["client_id", "command"]
    frame = error_frame("room_rate", "Too many", command="room_say", client_id="abc")
    assert frame == {"type": "error", "code": "room_rate", "message": "Too many",
                     "command": "room_say", "client_id": "abc"}
    assert list(frame) == ["type", "code", "message", "command", "client_id"]


def test_error_frame_refuses_an_unknown_code():
    """MUTATION: drop the check in error_frame - red."""
    assert error_frame("access_denied", "Access denied") == {
        "type": "error", "code": "access_denied", "message": "Access denied"}
    with pytest.raises(ValueError, match="access_denid"):
        error_frame("access_denid", "Access denied")
    # The command a frame answers must be a type a client can send. MUTATION: drop the
    # CLIENT_TYPES check - red.
    assert error_frame("access_denied", "Access denied", command="load_session")["command"] == "load_session"
    with pytest.raises(ValueError, match="no_such"):
        error_frame("access_denied", "Access denied", command="no_such")
    # The gate's answers echo nothing. MUTATION: give refusal_frame a command - red.
    for code in ("unknown_type", "bad_frame"):
        frame = ws_protocol.refusal_frame(code)
        assert set(frame) == {"type", "code", "message"} and frame["code"] == code
    assert set(ws_protocol.COMMAND_REFUSALS) == {"unknown_type", "bad_frame"}
    assert all(meaning for meaning in ERROR_CODES.values())


# ── the gate ────────────────────────────────────────────────────────────────

def _reference(text):
    """An independent reading of what the gate must answer."""
    try:
        value = json.loads(text)
    except Exception:
        return None, "bad_frame"
    if not isinstance(value, dict):
        return None, "bad_frame"
    kind = value.get("type")
    if isinstance(kind, str) and kind in CLIENT_TYPES:
        return value, None
    return None, "unknown_type"


# Rows the fuzz or the spec named, fixed so a later change cannot lose them.
_ROWS = [
    ("not json", "bad_frame"),
    ("", "bad_frame"),
    ("[1]", "bad_frame"),
    ('"chat"', "bad_frame"),
    ("null", "bad_frame"),
    ("[" * 100000, "bad_frame"),
    ("{" * 50000, "bad_frame"),
    ("1" * 5000, "bad_frame"),               # longer than the int parser's digit limit
    ('{"type": "chat"', "bad_frame"),        # truncated
    ('{"type": ["chat"]}', "unknown_type"),  # unhashable: must not reach the set lookup
    ('{"type": {"a": 1}}', "unknown_type"),
    ('{"type": null}', "unknown_type"),
    ('{"type": 7}', "unknown_type"),
    ("{}", "unknown_type"),
    ('{"type": "no_such"}', "unknown_type"),
    ('{"type": "\\ud800"}', "unknown_type"),  # a lone surrogate
    ('{"type": "Chat"}', "unknown_type"),
    ('{"type": "chat", "x": NaN, "y": Infinity}', None),
    ('{"type": "get_sessions"}', None),
]


@pytest.mark.parametrize("text,code", _ROWS)
def test_the_gate_rows(text, code):
    """MUTATION: test `type in CLIENT_TYPES` without the string check - the list row raises,
    red; let a non-object through - red."""
    cmd, got = read_command(text)
    assert got == code
    assert (cmd is None) == (code is not None)
    if code is None:
        assert cmd["type"] in CLIENT_TYPES


def _draw(rng: random.Random) -> str:
    names = sorted(CLIENT_TYPES)
    pick = rng.randrange(12)
    if pick == 0:
        return json.dumps({"type": rng.choice(names), "sessionId": "web-chat-1"})
    if pick == 1:
        return json.dumps({"type": rng.choice(names) + rng.choice(["_x", "", " "])})
    if pick == 2:
        return json.dumps({"type": rng.choice([None, 3, 2.5, [], ["chat"], {}, True])})
    if pick == 3:
        value = rng.choice([[], 1, "s", None, True, 1.5, {"a": 1}])
        return json.dumps(value)
    if pick == 4:
        full = json.dumps({"type": rng.choice(names), "text": "x" * rng.randrange(20)})
        return full[:rng.randrange(len(full) + 1)]
    if pick == 5:
        depth = rng.choice([1, 10, 900, 1100, 5000, 100000])
        return "[" * depth + "]" * (depth if rng.random() < 0.5 else 0)
    if pick == 6:
        return '{"type": "chat", "n": ' + rng.choice(["NaN", "Infinity", "-Infinity"]) + "}"
    if pick == 7:
        return '{"type": "chat", "n": ' + "9" * rng.choice([10, 4300, 4301, 5000]) + "}"
    if pick == 8:
        return '{"type": "' + rng.choice(["\\ud800", "\\udfff", "chat\\u0000"]) + '"}'
    if pick == 9:
        return "".join(chr(rng.randrange(32, 0x2FFF)) for _ in range(rng.randrange(30)))
    if pick == 10:
        return json.dumps({"kind": rng.choice(names)})
    return json.dumps({"type": rng.choice(names), "nested": [[{"a": [1]}]] * rng.randrange(3)})


def test_the_gate_against_a_reference():
    """2,000 seeded frames: never raises, a command only with no code and equal to the parsed
    value, a code always one of the two. Larger draws run outside the suite (see the module
    docstring of vaf/harness/ws_protocol.py for the cost shape). MUTATION: answer
    `unknown_type` for a non-object - red."""
    rng = random.Random(569)
    for _ in range(2000):
        text = _draw(rng)
        cmd, code = read_command(text)
        ref_cmd, ref_code = _reference(text)
        assert code == ref_code, text[:200]
        assert code in (None, "bad_frame", "unknown_type")
        if code is None:
            assert cmd == ref_cmd
        else:
            assert cmd is None


# ── the one protocol doc ────────────────────────────────────────────────────

def _flow_section(heading: str) -> str:
    """The text from `heading` to the next heading of level two or three, or to the end."""
    text = FLOW.read_text(encoding="utf-8")
    start = text.index(heading)
    after = start + len(heading)
    ends = [i for i in (text.find("\n### ", after), text.find("\n## ", after)) if i != -1]
    return text[start:min(ends) if ends else len(text)]


def _backticked(text: str):
    return set(re.findall(r"`([a-z_0-9]+)`", text))


def _bullets(text: str):
    """Each list item of `text` with its continuation lines joined (nested items too)."""
    items, current = [], None
    for line in text.splitlines():
        match = re.match(r"^\s*- (.*)", line)
        if match:
            if current is not None:
                items.append(current)
            current = match.group(1)
        elif current is not None and line.startswith("  "):
            current += " " + line.strip()
        elif current is not None and not line.strip():
            items.append(current)
            current = None
    if current is not None:
        items.append(current)
    return items


# The leading run of a bullet: backticked names, each with an optional parenthetical, joined by
# commas, slashes, "and" or "or" (`- `delete_skill` (`{ skill_id }`), `get_skill_source` ...`).
_LEAD = re.compile(r"^((?:`[a-z_0-9]+`(?:\s*\([^)]*\))?(?:\s*(?:,|/|and|or)\s*)?)+)")


def _without_parentheses(text: str) -> str:
    out, depth = [], 0
    for char in text:
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(char)
    return "".join(out)


def documented_types(heading: str):
    """The types that own a line in a subsection: they open a bullet (its leading run of
    names), or a group bullet (`- **Skills:** ...`) names them outside its parentheses. A name
    mentioned in passing in another type's line (a field called `error`, a frame another
    bullet answers with) does not count."""
    owned = set()
    for item in _bullets(_flow_section(heading)):
        if item.startswith("**"):
            owned |= _backticked(_without_parentheses(item))
        else:
            match = _LEAD.match(item)
            if match:
                owned |= _backticked(match.group(1))
    return owned


def test_the_section_reader_takes_a_last_section_to_the_end(tmp_path, monkeypatch):
    """A subsection with no heading after it runs to the end of the file. MUTATION: look only
    for the next level-three heading - red (ValueError)."""
    doc = tmp_path / "flow.md"
    doc.write_text("## Message Types\n\n### Server → Client\n\n- `a`: last.\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "FLOW", doc)
    assert _flow_section("### Server → Client").endswith("- `a`: last.\n")
    assert documented_types("### Server → Client") == {"a"}


def test_flow_doc_names_every_registered_type():
    """Every registered type owns a line in its direction's subsection of the one protocol
    doc. MUTATION: delete the line of `stop_generation` - red; drop the `state_full` line
    (it is still named in passing elsewhere) - red."""
    client = documented_types("### Client → Server")
    server = documented_types("### Server → Client")
    assert CLIENT_TYPES <= client, sorted(CLIENT_TYPES - client)
    assert SERVER_TYPES <= server, sorted(SERVER_TYPES - server)


def test_flow_doc_states_version_and_codes():
    """MUTATION: remove the `bad_frame` row - red; remove the `blocked` row - red."""
    section = _flow_section("### Version, registry and errors")
    assert "`protocolVersion`" in section and f"version {ws_protocol.PROTOCOL_VERSION}" in section
    assert "vaf/harness/ws_protocol.py" in section and "web/lib/wsProtocol.ts" in section
    rows = set(re.findall(r"^\|\s*`([a-z_]+)`\s*\|", section, re.MULTILINE))
    assert rows == set(ERROR_CODES), sorted(rows ^ set(ERROR_CODES))
    # A stranger's client shows its own words per code: the message is English and not meant to
    # be matched. Of the TypeScript's type lists, the client one is consumed by one cast only,
    # and the server one types the listeners' frames. MUTATION: drop either sentence.
    flat = " ".join(section.split())
    assert ("`message` is English, may be reworded in a later version, and is not meant to be "
            "matched") in flat
    assert "shows its own localised text per `code`" in flat
    assert "The client type list is consumed by one cast only" in flat
    assert "The server type list is what `ServerFrame` is built from" in flat
    # Answer frames and the command an error frame names. MUTATION: drop either bullet - red.
    assert "**Answer frames.** An answer the server builds with an `error` text" in flat
    assert "non-null exactly when `error` is" in flat
    assert "`command` names the client type the frame answers" in flat


def test_the_client_type_list_is_consumed_by_one_cast():
    """The protocol doc says the web UI consumes `ClientFrameType` by one cast only; a second
    use (typed sends, for one) makes that sentence false. MUTATION: add a second
    `as ClientFrameType` to page.tsx - red."""
    uses = []
    for sub in ("app", "components", "lib", "hooks"):
        for path in sorted((ROOT / "web" / sub).rglob("*.ts*")):
            if "node_modules" in path.parts or path.name == "wsProtocol.ts":
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if "ClientFrameType" in line and not line.lstrip().startswith("import "):
                    uses.append(f"{path.relative_to(ROOT).as_posix()}:{number}")
    assert len(uses) == 1, (
        f"ClientFrameType is used at {uses}; the client type list paragraph of "
        "docs/web-ui/WEBUI_WEBSOCKET_FLOW.md says it is consumed by one cast only, so update "
        "that sentence and the count here")
    page = (ROOT / "web" / "app" / "page.tsx").read_text(encoding="utf-8")
    assert page.count("as ClientFrameType") == 1, "anchor lost: the one ClientFrameType cast"


def test_no_doc_claims_what_the_page_no_longer_does():
    """The page handles `sidebar_documents_denied` and shows no contact-reply banner; the
    registry no longer lists types sent by nothing. MUTATION: restore "The web UI does not
    handle it." on the `sidebar_documents_denied` line - red; restore the single combined
    reason on that line - red; restore the banner clause in FRONT_OFFICE.md - red; restore
    the registry's "sent by nothing" sentence - red."""
    server = [item for item in _bullets(_flow_section("### Server → Client"))
              if item.startswith("`sidebar_documents_denied`")]
    assert len(server) == 1
    assert "does not handle it" not in server[0]
    for name in ("`access_denied`", "`unreadable`", "`not_owned`",
                 "`main.sidebarDocumentsDenied`", "`main.sidebarDocumentsUnreadable`",
                 "`main.sidebarDocumentsNotOwned`"):
        assert name in server[0], name
    assert "not_owned" + "_or_unreadable" not in server[0]
    front = " ".join((ROOT / "docs" / "agents" / "FRONT_OFFICE.md").read_text(encoding="utf-8").split())
    assert "the Web UI's banner are still in place" not in front
    assert "the Web UI's approval banner is gone" in front
    assert "sent by nothing" not in " ".join(ws_protocol.__doc__.split())
    flow = " ".join(FLOW.read_text(encoding="utf-8").split())
    assert "The UI shows Approve/Reject" not in flow
    assert "`history_update`, `contact_reply_pending`, `session_unread`" not in flow


def test_flow_doc_says_what_holds_a_reload_and_who_deletes_a_room():
    """The doc names every kind of work that holds a protocol reload (the fields of
    `UnsavedWork` in web/lib/socketAccount.ts), which of them wait without a limit and which for
    at most the named ceiling, how long an unconfirmed artifact edit counts, that markup a model
    wrote cannot pose as any of it, and says that only a room's host deletes it (`Room.delete`).
    MUTATION: drop "a live voice call" from the doc - red; drop the dictation - red; drop the
    ceiling - red; drop the voice-call boundary - red; drop the shield sentence - red; write "its
    host or a leader" back - red."""
    flat = " ".join(_flow_section("### Version, registry and errors").split())
    for kind in ("text, an attached image or a marked range in the composer",
                 "a draft kept for another chat", "Document Editor or Code Viewer with unsaved changes",
                 "a reply still streaming or awaited in any chat, a workflow running in any chat, "
                 "a running sub-agent",
                 "a live voice call", "a dictation being recorded",
                 "a dictation waiting for its text (`stt_result`)",
                 "an artifact edit the server has not confirmed",
                 "a first message waiting for its chat", "any open dialog",
                 "a focused text field that is not empty", '`data-unsaved="true"`', "is not seen"):
        assert kind in flat, kind
    assert "**What the person holds** waits with no time limit" in flat
    assert "**Running work** waits for at most 10 minutes in a row (`PROTOCOL_RELOAD_CEILING_MS`)" in flat
    assert "it counts for 30 seconds after the edit, `ARTIFACT_CONFIRM_WINDOW_MS`" in flat
    assert "a closed socket drops them" in flat
    assert "removes `role`, `aria-modal`, `<dialog>` and every `data-*` attribute" in flat
    assert "a dictation between its recording and its send" in flat
    assert ("a voice call is not ended when the socket dies (`VoiceCallLayer` has no end of its own "
            "for that), so a call left open in an unattended tab holds the reload until it is hung up") in flat
    assert "that shield ends with the socket too" in flat
    assert ("after a chat switch it keeps holding the reload until its debounce fires, and is then "
            "sent to that chat") in flat
    assert "never to the chat open by then" in flat
    assert "belongs to the open chat alone: a chat switch ends it" in flat
    assert "so nothing typed is lost" not in flat
    client = " ".join(_flow_section("### Client → Server").split())
    assert "(its host only; anyone else is refused with `room_refused`)" in client
    assert "its host or a leader" not in client


def test_web_ui_md_has_no_second_list():
    """WEB_UI.md points at the protocol doc and lists no type of its own.
    MUTATION: restore the "### Client → Server Messages" heading in WEB_UI.md - red."""
    text = WEB_UI.read_text(encoding="utf-8")
    start = text.index("## WebSocket Protocol")
    nxt = text.find("\n## ", start + 5)
    section = text[start:nxt if nxt != -1 else len(text)]
    assert "WEBUI_WEBSOCKET_FLOW.md#message-types" in section
    assert "### " not in section
    assert not (_backticked(section) & (CLIENT_TYPES | SERVER_TYPES)), sorted(
        _backticked(section) & (CLIENT_TYPES | SERVER_TYPES))
