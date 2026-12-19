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


# The two helpers of web_server.py that build a frame from a type name handed to them
# (`{"type": kind, ...}`): the wait notices and the attachment index's progress.
_FRAME_BUILDERS = frozenset({"_queue_wait_sender", "_notify_attachment_index"})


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
    web modules, and every literal frame type at a web sink call anywhere in vaf/. What the UI
    handles and nothing sends is exactly the three named in the registry's docstring.
    MUTATION: remove `chat_wait` from SERVER_OWN_TYPES - red."""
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
    assert unsent == {"api_models", "contact_reply_pending", "config"}, sorted(unsent)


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
    assert NOT_ON_THE_WIRE == frozenset({"turn_left_queue", "coder_output"})
    assert PORT_FRAME_TYPES == vaf.UI_EVENT_TYPES - NOT_ON_THE_WIRE
    assert SERVER_TYPES == PORT_FRAME_TYPES | SERVER_OWN_TYPES
    assert "turn_left_queue" not in SERVER_TYPES and "coder_output" not in SERVER_TYPES
    assert ws_protocol.PROTOCOL_VERSION == 1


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
    used = {call.args[0].value for call in calls}
    # Every code but the gate's two (sent through refusal_frame) has a site here.
    assert used == set(ERROR_CODES) - {"unknown_type", "bad_frame"}, sorted(used)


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
    assert [k.arg for k in rate[0].keywords] == ["client_id"]
    frame = error_frame("room_rate", "Too many", client_id="abc")
    assert frame == {"type": "error", "code": "room_rate", "message": "Too many", "client_id": "abc"}


def test_error_frame_refuses_an_unknown_code():
    """MUTATION: drop the check in error_frame - red."""
    assert error_frame("access_denied", "Access denied") == {
        "type": "error", "code": "access_denied", "message": "Access denied"}
    with pytest.raises(ValueError, match="access_denid"):
        error_frame("access_denid", "Access denied")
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
    """MUTATION: remove the `bad_frame` row - red."""
    section = _flow_section("### Version, registry and errors")
    assert "`protocolVersion`" in section and f"version {ws_protocol.PROTOCOL_VERSION}" in section
    assert "vaf/harness/ws_protocol.py" in section and "web/lib/wsProtocol.ts" in section
    rows = set(re.findall(r"^\|\s*`([a-z_]+)`\s*\|", section, re.MULTILINE))
    assert rows == set(ERROR_CODES), sorted(rows ^ set(ERROR_CODES))
    # A stranger's client shows its own words per code: the message is English and not meant to
    # be matched. The type
    # lists of the TypeScript are generated, not yet consumed. MUTATION: drop either sentence.
    flat = " ".join(section.split())
    assert ("`message` is English, may be reworded in a later version, and is not meant to be "
            "matched") in flat
    assert "shows its own localised text per `code`" in flat
    assert "the two type lists are generated but not yet consumed" in flat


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
