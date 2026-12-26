# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The declared payload fields of the frames beyond the live views, pinned across every copy.

web/app/page.tsx rebuilds a frame key by key from `data`, typed by the generated `ServerFrame`,
whose values have their declared types (tests/test_payload_value_types.py): the type refuses a
stray read and a value read as another type, but a field a producer adds and the
rebuild does not copy is no error anywhere, it is absent. That is how the confirmation
dialog's redaction notes once never reached the dialog. The live views are pinned in
tests/test_live_view_wire_types.py; this file pins the other frames whose producers build
literal payloads:

- the framework's events, `vaf.core.agent_events.VAF_EVENT_FIELDS`: `gate_required` (the sink's
  vocabulary, built by the tool dispatch and the confirmation store), and the port's
  `model_download_progress`, `model_download_done`, `speaker_confirm_pending`, the Workflow
  Runtime panel's `workflow_start`, `workflow_update`, `workflow_output_stream` and
  `workflow_done`, and the task queue's `turn_left_queue`;
- the server's own frames, `vaf.harness.ws_protocol.SERVER_OWN_PAYLOAD_FIELDS`:
  `chat_queued`, which the attached terminal reads too, `maintenance_progress`,
  `workflow_run_state`, `workflow_error`, the four waiting places
  `chat_wait`, `stt_wait`, `voice_call_wait` and `document_preview_wait`, and
  `history_update`;
- the nested objects, `PAYLOAD_SHAPES`, `PAYLOAD_NESTED` and `SHAPE_NESTED` beside them:
  `history_update`'s `chatWait`, of the shape `chat_wait_place`, and its `messages`, a list of
  `history_message` (a chat's transcript elements), each with its lists of `history_image` and
  `history_file`;
- the four room frames, `room_transcript` (the member view, the door and the Veyllo App room),
  `room_invite_candidates`, `room_invitation` and `room_task_history`, and their 15 shapes:
  the room object (`room_view`) with its members, invitation, typing list, read positions,
  workers, tasks, votes and ballots, invitations and the Veyllo App room's state, a room's line
  (`room_line`), an account to invite, an agent invitation's briefing and a task of the record.
  Their objects are built inline where the server builds the frame, so the guard reads them as
  literals there (`_INLINE_SHAPES`, `shape_values` in tests/_page_frames.py); the Veyllo App
  room's view is read through the spread of its result (`_PROVEN_SPREADS`) and the presence
  lists through their anchor (`_PROVEN_LISTS`). The objects inside the live views are pinned in
  tests/test_live_view_wire_types.py; only the tables' union is checked here.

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

from _page_frames import (ALSO_READ, PAGE, PAGE_EXTRAS, PAGE_STORED, PAGE_UNREAD,
                          _bound_builder,
                          _branch_of, _code_text, _function_text, _module_def, _name_reads,
                          _nested_reads_of, _nested_unreadable_of, _own_returns, _trees,
                          followed_builders, name_bindings,
                          frame_producers, function_reads, function_unreadable, nested_sources,
                          page_nested_reads, page_nested_unreadable, page_reads,
                          page_unreadable, producer_callees, reader, second_reader,
                          shape_builder_keys,
                          shape_builder_literals, shape_builder_sources, shape_literals,
                          shape_values)
from test_live_view_wire_types import (_VIEW_ALWAYS, _VIEW_NESTED, _VIEW_SHAPE_NESTED,
                                       _VIEW_SHAPES)
from vaf.core.agent_events import UI_EVENT_TYPES, VAF_EVENT_FIELDS
from vaf.core.progress import (VAF_LIVE_VIEW_FIELDS, VAF_LIVE_VIEW_SHAPE_TYPES,
                               VAF_LIVE_VIEW_TYPES)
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
    "turn_left_queue": {"dropped", "turnId"},
}
_SERVER_OWN = {
    "chat_queued": {"client_id", "turnId"},
    "maintenance_progress": {"active", "done", "error", "kind", "pct", "phase", "total"},
    "workflow_run_state": {"state", "workflowId"},
    "workflow_error": {"code", "error"},
    "chat_wait": {"eta_ms", "more", "position", "waited_ms"},
    "stt_wait": {"eta_ms", "position", "waited_ms"},
    "voice_call_wait": {"eta_ms", "position", "resource", "waited_ms"},
    "document_preview_wait": {"eta_ms", "name", "position", "waited_ms"},
    "history_update": {"autoLoad", "chatWait", "currentStatus", "isActive", "live", "messages"},
    "room_transcript": {"ack", "messages", "room"},
    "room_invite_candidates": {"accounts", "directory"},
    "room_invitation": {"invitation"},
    "room_task_history": {"tasks"},
}
_DECLARED = {**_EVENTS, **_SERVER_OWN}
ROOM_PY = "vaf/core/app_link/room.py"
# The nested objects of the server's own frames, literal for the same reason: shape -> fields,
# type -> field -> shape reference, and shape -> field -> shape reference. The live views' are
# literal beside their fields (tests/test_live_view_wire_types.py, `_VIEW_SHAPES`).
_SHAPES = {
    "chat_wait_place": {"eta_ms", "more", "position"},
    "history_message": {"content", "files", "images", "kind", "role", "round", "roundAnswer",
                        "timestamp", "toolId", "toolName", "toolStatus", "turnId"},
    "history_image": {"name", "url"},
    "history_file": {"name", "path", "purpose", "toolId"},
    "room_view": {"agentMode", "agentPeer", "agentWorkers", "appRoom", "canInvite", "canManage",
                  "closed", "createdAt", "id", "invitations", "invited", "me", "members",
                  "members_list", "mission", "readPositions", "role", "roomId", "roomKind",
                  "shared", "tasks", "title", "topic", "typing", "votes"},
    "room_member": {"can", "card", "kind", "label", "lease", "partner", "partnerLabel", "peer",
                    "protected", "role", "stale"},
    "room_invited": {"by", "expiresAt", "invitationId"},
    "room_typing": {"kind", "label", "peer"},
    "room_read_position": {"label", "peer", "readAt", "readTo"},
    "room_worker": {"done", "started", "status", "task", "total", "type"},
    "room_task": {"assignee", "id", "progress", "quiet", "reports", "requester", "result",
                  "silentFor", "status", "title", "ts"},
    "room_vote": {"askedBy", "ballots", "closed", "deadline", "everyoneVoted", "id", "mine",
                  "options", "question", "tally", "voted", "waitingFor"},
    "room_ballot": {"choice", "label"},
    "room_invitation_entry": {"acceptedAs", "decidedAt", "display", "expiresAt", "id",
                              "invitedBy", "kind", "mintedAt", "status"},
    "app_room_state": {"agentName", "canWrite", "connected", "devices", "handle", "reason",
                       "sessions"},
    "room_line": {"code", "device", "files", "id", "kind", "label", "lamport", "msg", "peer",
                  "pending", "reason", "reply_to", "resend_of", "resent", "role", "seconds",
                  "state", "text", "to", "toLabel", "ts", "verdict"},
    "room_invite_account": {"expiresAt", "online", "state", "username"},
    "room_invitation_brief": {"briefing", "display", "expiresAt", "id", "role"},
    "room_task_record": {"assignee", "id", "reports", "requester", "result", "started", "status",
                         "title", "ts"},
}
_NESTED = {"history_update": {"chatWait": "chat_wait_place", "messages": "history_message[]"},
           "room_transcript": {"messages": "room_line[]", "room": "room_view"},
           "room_invite_candidates": {"accounts": "room_invite_account[]"},
           "room_invitation": {"invitation": "room_invitation_brief"},
           "room_task_history": {"tasks": "room_task_record[]"}}
_SHAPE_NESTED = {"history_message": {"files": "history_file[]", "images": "history_image[]"},
                 "room_view": {"agentWorkers": "room_worker[]", "appRoom": "app_room_state",
                               "invitations": "room_invitation_entry[]",
                               "invited": "room_invited", "members_list": "room_member[]",
                               "readPositions": "room_read_position[]", "tasks": "room_task[]",
                               "typing": "room_typing[]", "votes": "room_vote[]"},
                 "room_vote": {"ballots": "room_ballot[]"}}
# The keys every object of a shape carries, whichever builder made it: each returned literal
# holds them itself. Literal beside `SHAPE_REQUIRED`, which the registry derives from the `?` of
# its tables; the live views' are `_VIEW_ALWAYS`.
_ALWAYS = {
    "chat_wait_place": {"eta_ms", "more", "position"},
    "history_message": {"content", "role", "timestamp"},
    "history_image": {"name", "url"},
    "history_file": {"name", "path"},
    # The door, the member view and the Veyllo App room each build these.
    "room_view": {"id", "roomId", "title", "roomKind", "closed", "members", "me", "members_list",
                  "canManage", "canInvite"},
    "room_member": {"peer", "label", "role"},
    "room_line": {"id", "peer", "label", "role", "kind", "text", "ts", "to"},
    **{shape: _SHAPES[shape] for shape in (
        "room_invited", "room_typing", "room_read_position", "room_worker", "room_task",
        "room_vote", "room_ballot", "room_invitation_entry", "app_room_state",
        "room_invite_account", "room_invitation_brief", "room_task_record")},
}
# The shapes whose objects are built inline where the frame is built (a dict literal, a list
# display or comprehension of them, an accumulator, `shape_values` in tests/_page_frames.py),
# not only by a builder. The history shapes stay builder-only: their writers copy and merge.
_INLINE_SHAPES = frozenset({
    "room_view", "room_member", "room_invited", "room_typing", "room_read_position",
    "room_worker", "room_task", "room_vote", "room_ballot", "room_invitation_entry",
    "app_room_state", "room_line", "room_invite_account", "room_invitation_brief",
    "room_task_record"})
# The one field of a shape that is a routing key's name and no stamp: the room object's own id.
_OWN_ID_FIELDS = {"room_view": {"roomId"}}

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
    # A worker card of the viewer's agent, and a line of the Veyllo App room.
    "room_worker": {(WEB_SERVER, "_worker_card_entry")},
    "room_line": {(ROOM_PY, "_line")},
}
# The keys written into an object of a shape after its builder made it, each by its one writer:
# an answer's files (pinned by test_the_history_list_functions_build_no_element_of_their_own)
# and a prompt's turn (pinned by test_the_prompts_keep_their_shape).
_SHAPE_WRITERS = {"history_message": {"files": (WEB_SERVER, "_attach_created_files"),
                                      "turnId": (LIVE_VIEW, "set_prompt")},
                  # A line of the Veyllo App room the person sent again (pinned by
                  # test_the_app_room_lines_come_from_their_builder).
                  "room_line": {"resent": (ROOM_PY, "_build")}}
# The one builder of a list of a shape (`<shape>[]`): every value of a list field is a call of
# it (a frame may also send `[]`).
_LIST_BUILDERS = {"history_message": (WEB_SERVER, "_history_projection"),
                  "history_image": (WEB_SERVER, "_projected_images"),
                  "room_line": (ROOM_PY, "transcript"),
                  "room_worker": (WEB_SERVER, "_viewer_agent_workers"),
                  "room_invitation_entry": (WEB_SERVER, "_room_invitations")}
# The list builders whose returns the inline walk reads in the forms of an inline list; the
# others are pinned by their bodies (the transcript's and the images' here, the Veyllo App
# room's lines by test_the_app_room_lines_come_from_their_builder).
_READ_LIST_BUILDERS = {"room_worker": _LIST_BUILDERS["room_worker"],
                       "room_invitation_entry": _LIST_BUILDERS["room_invitation_entry"]}

# The calls that name a declared type with no payload after them, each with why it builds none.
_NOT_PRODUCERS = frozenset({
    # Announces to the listeners a gate payload the store already holds; the payload is one of
    # the two `gate_required` literals the scan reads (tool_dispatch.py, the store's fallback).
    ("vaf/core/confirmation_store.py", "_notify"),
    # Drops the replay ring's key of a run's output lines when the next run starts; it builds
    # no frame.
    ("vaf/harness/live_view.py", "pop"),
})

# The spreads the guard's anchor proves, each with the builder whose dict-literal returns the
# scan reads in its place: the Veyllo App room's view, which `open_app_room` spreads into its
# frame (test_the_app_view_is_the_room_view_builder proves the one binding).
_PROVEN_SPREADS = {(WEB_SERVER, "**_app_view"): (ROOM_PY, "view")}
# The lists the guard's anchor proves: the member view's typing list and read positions are
# the two elements of the tuple `derive_room_presence` returns, each an accumulator of inline
# literals (test_the_presence_lists_come_from_derive_room_presence).
_PROVEN_LISTS = {(WEB_SERVER, "typing"): ("derive_room_presence", 0),
                 (WEB_SERVER, "read_positions"): ("derive_room_presence", 1)}
_SCAN = dict(builders=_SPREAD_BUILDERS, proven_spreads=_PROVEN_SPREADS)
_WALK = dict(not_producers=_NOT_PRODUCERS, builders=_SPREAD_BUILDERS,
             proven_spreads=_PROVEN_SPREADS, inline=_INLINE_SHAPES,
             read_lists=_READ_LIST_BUILDERS, proven_lists=_PROVEN_LISTS)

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
    sites, _ = frame_producers(kind, _NOT_PRODUCERS, **_SCAN)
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
    sites, _ = frame_producers(kind, _NOT_PRODUCERS, **_SCAN)
    assert sites, f"anchor lost: no producer of {kind} under vaf/"
    built = set().union(*(_site_keys(kind, keys) for _, keys in sites))
    assert built == _declared(kind), (
        f"{kind}: declared but built by no producer: {sorted(_declared(kind) - built)}. Remove "
        "the field from the declaration (a removal is a /ws break: CHANGELOG line, and the page "
        "stops reading it), or build it in a producer")


def test_the_non_producers_are_still_there() -> None:
    """A listed non-producer that no longer exists is a stale allowance, and so is a proven
    spread no frame spreads any more. A proven spread is no entry of _NOT_PRODUCERS: there its
    plain excuse would swallow the spread when the proven entry went. MUTATIONS: add an unused
    ("vaf/x.py", "f") to _NOT_PRODUCERS - red; add an unused (WEB_SERVER, "**_x") to
    _PROVEN_SPREADS - red; remove (WEB_SERVER, "**_app_view") from _PROVEN_SPREADS - red
    (the scan raises at the spread)."""
    excused = set().union(*(frame_producers(kind, _NOT_PRODUCERS, **_SCAN)[1]
                            for kind in _DECLARED))
    assert set(_PROVEN_SPREADS) <= excused, (
        f"_PROVEN_SPREADS lists {sorted(set(_PROVEN_SPREADS) - excused)}, which no declared "
        "frame spreads any more; remove the entry")
    excused -= set(_PROVEN_SPREADS)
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
    """The nested tables are read-only at both levels, equal the literal tables here and those of
    the live views, nest only declared fields of declared types and shapes, use every shape,
    follow the generator's name rules and hold no routing stamp. The shapes are the union of the
    framework's and the server's own, no name in both, each its source's map with the `?` taken
    off every value type, and SHAPE_REQUIRED holds the fields without one: 174 of the 223.
    MUTATIONS: derive PAYLOAD_NESTED from SERVER_OWN_PAYLOAD_FIELD_TYPES alone - red; build the
    union's maps writable (`dict(...)`) - red; keep the `?` in the union - red; drop the `?` of
    room_line.verdict - red; write "str?" for room_ballot.label - red; move coder_git into
    SERVER_OWN_SHAPE_TYPES - red;
    nest chatWait under chat_wait instead of history_update - red; add an unused shape - red; name
    a shape "ChatPlace" - red; name one "RoomBallot" - red; write messages as "history_message"
    (no `[]`) - red; nest a field the shape does not declare in SHAPE_NESTED - red; drop
    _OWN_ID_FIELDS - red (room_view holds roomId)."""
    shapes, nested = ws_protocol.PAYLOAD_SHAPES, ws_protocol.PAYLOAD_NESTED
    shape_nested = ws_protocol.SHAPE_NESTED
    for table in (shapes, nested, shape_nested):
        assert isinstance(table, types.MappingProxyType)
    for name, table in (("PAYLOAD_NESTED", nested), ("SHAPE_NESTED", shape_nested)):
        assert all(isinstance(inner, types.MappingProxyType) for inner in table.values()), (
            f"a nesting of {name} is a plain dict; wrap it in MappingProxyType")
    assert all(isinstance(fields, frozenset) for fields in shapes.values())
    own = ws_protocol.SERVER_OWN_SHAPE_TYPES
    assert isinstance(own, types.MappingProxyType)
    assert isinstance(ws_protocol.PAYLOAD_SHAPE_TYPES, types.MappingProxyType)
    assert {shape: set(fields) for shape, fields in own.items()} == _SHAPES
    assert not set(own) & set(VAF_LIVE_VIEW_SHAPE_TYPES), "a shape declared in both tables"
    declared = {**VAF_LIVE_VIEW_SHAPE_TYPES, **own}
    assert set(ws_protocol.PAYLOAD_SHAPE_TYPES) == set(declared)
    for shape, fields in declared.items():
        plain = ws_protocol.PAYLOAD_SHAPE_TYPES[shape]
        assert isinstance(plain, types.MappingProxyType), f"{shape}'s value types are writable"
        assert dict(plain) == {field: token.removesuffix("?") for field, token
                               in fields.items()}, f"PAYLOAD_SHAPE_TYPES[{shape!r}]"
    required = ws_protocol.SHAPE_REQUIRED
    assert isinstance(required, types.MappingProxyType)
    assert all(isinstance(fields, frozenset) for fields in required.values())
    always = {**_VIEW_ALWAYS, **_ALWAYS}
    assert set(required) == set(always)
    off = {shape: sorted(fields ^ always[shape]) for shape, fields in required.items()
           if fields != always[shape]}
    assert not off, f"presence is declared otherwise than pinned here: {off}"
    marked = {(shape, field) for shape, fields in declared.items()
              for field, token in fields.items() if token.endswith("?")}
    assert (len(required), sum(map(len, required.values())), len(marked)) == (39, 174, 49)
    assert {shape: set(fields) for shape, fields in shapes.items()} == {**_VIEW_SHAPES, **_SHAPES}
    assert {kind: dict(inner) for kind, inner in nested.items()} == {**_VIEW_NESTED, **_NESTED}
    assert {shape: dict(inner) for shape, inner in shape_nested.items()} == {
        **_VIEW_SHAPE_NESTED, **_SHAPE_NESTED}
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
        stamps = fields & ROUTING_KEYS - _OWN_ID_FIELDS.get(shape, set())
        assert not stamps, f"{shape} holds the routing stamps {sorted(stamps)}; remove them"
    # The one exception is the room object's own id, which the page reads as data.room.roomId.
    for shape, own in _OWN_ID_FIELDS.items():
        assert own <= ROUTING_KEYS and own <= shapes[shape], (shape, own)


def _spelled(source: str) -> str:
    """``source`` the way this Python's ast.unparse writes it, to compare with one: 3.10 puts
    parentheses around an unpacked target, "(a, b) = f()", where later versions write none."""
    return ast.unparse(ast.parse(source).body[0])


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


def _requires_what_all_build(shape: str, literals: list) -> None:
    """`literals`, `(where, keys)` of every literal that builds an object of `shape`: each holds
    every field the shape requires, and a field they all hold is required."""
    required = ws_protocol.SHAPE_REQUIRED[shape]
    short = [f"{where}: {sorted(required - keys)}" for where, keys in literals if required - keys]
    assert not short, (
        f"a {shape} without a field the declaration says every one has: {short}; build it in the "
        "literal, or end its value type in `?` in the shape's table "
        "(vaf/harness/ws_protocol.py), which is a break for a client")
    common = frozenset.intersection(*(frozenset(keys) for _, keys in literals))
    assert common == required, (
        f"every literal that builds a {shape} holds {sorted(common - required)}, declared as "
        "optional; drop the `?` in the shape's table (vaf/harness/ws_protocol.py)")


@pytest.mark.parametrize("shape", sorted(set(_SHAPES) - _INLINE_SHAPES))
def test_every_shape_builder_builds_its_fields(shape: str) -> None:
    """The returns of the shape's builders (a dict literal, a name bound once to one and
    stored into by literal keys only, or None) build only its fields, the keys every returned
    literal holds are exactly the ones the shape requires (`SHAPE_REQUIRED`), and the builders
    with the writers that add a key afterwards (`_SHAPE_WRITERS`, each of which writes its key)
    build every field. MUTATIONS: add "waited_ms" to _session_chat_wait's literal - red; a decorator
    on _session_chat_wait - red; `entry["x"] = 1` in _stored_entry - red; store a computed
    key in _file_chip - red (raises); drop `name` from _projected_image's first literal - red;
    drop `files` from _SHAPE_WRITERS - red; make _attach_created_files write the chips under
    another key - red; `"purpose": ""` in _file_chip's literal - red (always there then)."""
    built, literals = set(), []
    for rel, name in sorted(_SHAPE_BUILDERS[shape]):
        keys, _ = shape_builder_keys(rel, name)
        assert keys, f"anchor lost: {rel} {name} returns no dict literal"
        beyond = keys - _SHAPES[shape]
        assert not beyond, (
            f"{rel} {name} builds {sorted(beyond)} into {shape}, which the shape does not "
            "declare; declare the field in PAYLOAD_SHAPES (vaf/harness/ws_protocol.py) and read "
            "it in the page in the same change, or drop it")
        literals += [(f"{rel} {name}", literal) for literal in shape_builder_literals(rel, name)]
        built |= keys
    _requires_what_all_build(shape, literals)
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
    if shape in _INLINE_SHAPES:
        _inline_values_are_built_by_their_shape(owner, field, ref)
        return
    if table == "frame":
        sources = nested_sources(owner, field, _NOT_PRODUCERS, _SPREAD_BUILDERS,
                                 empty_list=is_list, proven_spreads=_PROVEN_SPREADS)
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


def _inline_values_are_built_by_their_shape(owner: str, field: str, ref: str) -> None:
    """A nested field of an inline shape (`_INLINE_SHAPES`) holds an object built inline, the
    shape's builder's call, for a list also an empty list, the shape's list builder's call or a
    list the guard's anchor proves; the walk raises on any other form (`shape_values`)."""
    shape, is_list = ref.removesuffix("[]"), ref.endswith("[]")
    records = shape_values(owner, field, **_WALK)
    assert records, f"anchor lost: nothing sets {owner}.{field}"
    allowed = set(_SHAPE_BUILDERS.get(shape, ()))
    if is_list and shape in _LIST_BUILDERS:
        allowed.add(_LIST_BUILDERS[shape])
    wrong = []
    for where, form, detail in sorted(records, key=str):
        if form == "call" and detail not in allowed:
            wrong.append((where, detail))
        elif form in ("empty", "proven") and not is_list:
            wrong.append((where, form))
        elif form == "proven" and detail not in _PROVEN_LISTS:
            wrong.append((where, detail))
    assert not wrong, (
        f"{owner}.{field} is made by {wrong}, not by a {shape} literal or "
        f"{sorted(allowed, key=str)}, the builders of {ref}; build the value there")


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
    assert set(_LIST_BUILDERS) == {"history_message", "history_image", "room_line",
                                   "room_worker", "room_invitation_entry"}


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
    builder, list builder, writer, proven spread's builder, proven list and read list builder
    still exists and is met. MUTATIONS: add an unused (web_server.py, "_x") to
    _SPREAD_BUILDERS - red; drop _session_activity from it - red (the forget repaint's spread
    raises); add an unused (WEB_SERVER, "x") to _PROVEN_LISTS - red; point
    _READ_LIST_BUILDERS' room_worker at another name - red."""
    followed = set().union(*(followed_builders(kind, _NOT_PRODUCERS, **_SCAN)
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
    # The proven spreads' builders, the proven lists' function and the read list builders.
    for rel, name in sorted(_PROVEN_SPREADS.values()):
        _function(rel, name)
    for (rel, _name), (func, _index) in sorted(_PROVEN_LISTS.items()):
        _function(rel, func)
    met = {detail for owner, inner in _SHAPE_NESTED.items() for field in inner
           if inner[field].removesuffix("[]") in _INLINE_SHAPES
           for _where, form, detail in shape_values(owner, field, **_WALK) if form == "proven"}
    assert met == set(_PROVEN_LISTS), (
        f"_PROVEN_LISTS lists {sorted(set(_PROVEN_LISTS) - met)}, which no room object holds "
        "any more; remove the entry")
    calls = {detail for owner, inner in list(_NESTED.items()) + list(_SHAPE_NESTED.items())
             for field in inner if inner[field].removesuffix("[]") in _INLINE_SHAPES
             for _where, form, detail in shape_values(owner, field, **_WALK) if form == "call"}
    stale = {shape: pair for shape, pair in _READ_LIST_BUILDERS.items()
             if pair not in calls or _LIST_BUILDERS.get(shape) != pair}
    assert not stale, f"_READ_LIST_BUILDERS lists {stale}, which no room object calls"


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
    assert comps == [_spelled("{k: v for k, v in p.items() if not k.startswith('_')}")], comps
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
    callees = producer_callees(kind, _NOT_PRODUCERS | anchors, **_SCAN)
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
    _, excused = frame_producers(kind, _NOT_PRODUCERS | anchors, **_SCAN)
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
    sites, _ = frame_producers("history_update", _NOT_PRODUCERS, **_SCAN)
    assert len(sites) >= 4, f"anchor lost: the history_update producers {sites}"
    missing = [where for where, keys in sites if "messages" not in keys]
    assert not missing, f"history_update without messages at {missing}"


@pytest.mark.parametrize("kind,field", _NESTED_FIELDS)
def test_the_page_reads_every_nested_field(kind: str, field: str) -> None:
    """A nesting the page stores whole into a declared state (`PAGE_STORED`) is read by that
    state's type instead (test_the_stored_room_objects_are_declared_shapes). MUTATION: delete
    `data.chatWait?.more` from the history_update branch - red."""
    if (kind, field) in PAGE_STORED:
        assert PAGE.read_text(encoding="utf-8").count(
            f"type {PAGE_STORED[(kind, field)]} = DeclaredShape<'{_NESTED[kind][field]}', {{") == 1
        return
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
    expected = sorted([_reader_rel(kind), *(path.relative_to(ROOT).as_posix()
                                            for name, path in ALSO_READ.items() if name == kind)])
    assert holders == expected, (
        f"{kind} is handled in {holders}, expected in {expected}; handle the "
        "frame in one listener, or name its file in READERS, a second one in ALSO_READ "
        "(tests/_page_frames.py)")


@pytest.mark.parametrize("kind", sorted(ALSO_READ))
def test_a_second_reader_reads_only_declared_fields(kind: str) -> None:
    """MUTATION: read data.drop in the live call's turn_left_queue branch - red."""
    reads, unreadable = second_reader(kind)
    assert not unreadable, unreadable
    assert reads & _declared(kind), f"anchor lost: {ALSO_READ[kind]} reads nothing of {kind}"
    stray = reads - _declared(kind) - PAGE_EXTRAS
    assert not stray, f"{ALSO_READ[kind]}'s {kind} branch reads {sorted(stray)}"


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
    `<param>.get("k")` and `<param>["k"]` (``_name_reads`` with the parameter's name)."""
    rel = path.relative_to(ROOT).as_posix()
    found = [node for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]
    assert len(found) == 1, f"anchor lost: {rel} {name}"
    func = found[0]
    assert len(func.args.args) > index, f"anchor lost: {rel} {name} has no parameter {index}"
    return _name_reads(path, name, func.args.args[index].arg)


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


def test_the_terminal_reads_the_queues_frames() -> None:
    """The attached terminal ends its messages by `chat_queued` and `turn_left_queue`, so a renamed field would leave them counted for good: it reads every
    field of the first and no undeclared one of either. `turnId` is read by `_turn_of`.
    MUTATION: make _on_chat_queued read frame.get("clientId") - red."""
    turn = _param_reads(SERVICE_BRIDGE, "_turn_of", 0)
    assert turn == {"turnId"}, f"anchor lost: {turn}"
    source = SERVICE_BRIDGE.read_text(encoding="utf-8")
    for kind, name in (("chat_queued", "_on_chat_queued"), ("turn_left_queue", "_on_turn_left")):
        body = source[source.index(f"def {name}("):]
        assert "_turn_of(frame)" in body[:body.index("\n    def ", 1)], f"anchor lost: {name}"
        reads = (_param_reads(SERVICE_BRIDGE, name, 1) | turn) - ROUTING_KEYS
        assert reads == _declared(kind), (
            f"vaf/cli/tui_app/service_bridge.py {name} reads {sorted(reads)} of {kind}, which "
            f"declares {sorted(_declared(kind))}")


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
    "turn_left_queue": (EMBEDDING_DOC, "| `turn_left_queue` |"),
    "chat_queued": (FLOW_DOC, "- `chat_queued`:"),
    "maintenance_progress": (FLOW_DOC, "- `maintenance_progress`:"),
    "workflow_run_state": (FLOW_DOC, "- `workflow_run_state`:"),
    "workflow_error": (FLOW_DOC, "- `workflow_error`:"),
    "chat_wait": (FLOW_DOC, "- `chat_wait`:"),
    "history_update": (FLOW_DOC, "- `history_update`:"),
    "document_preview_wait": (FLOW_DOC, "- `document_preview_wait` ("),
    "stt_wait": (FLOW_DOC, "- **Speech:** `stt_result`"),
    "voice_call_wait": (FLOW_DOC, "- **Live call (voice agent):**"),
    "room_transcript": (FLOW_DOC, "- `room_transcript`:"),
    "room_invite_candidates": (FLOW_DOC, "- `room_invite_candidates` (`{ roomId"),
    "room_invitation": (FLOW_DOC, "- `room_invitation` (`{ roomId"),
    "room_task_history": (FLOW_DOC, "- `room_task_history` (`{ roomId"),
}
# The canonical doc of each declared shape: the row of the frame that nests it (for a room
# line, the agent room's and the Veyllo App room's rows together).
_SHAPE_DOC_ROWS = {
    **{shape: ((FLOW_DOC, "- `history_update`:"),)
       for shape in ("chat_wait_place", "history_message", "history_image", "history_file")},
    **{shape: ((FLOW_DOC, "- `room_transcript`:"),)
       for shape in ("room_view", "room_member", "room_invited", "room_typing",
                     "room_read_position", "room_worker", "room_task", "room_vote",
                     "room_ballot", "room_invitation_entry")},
    "app_room_state": ((FLOW_DOC, "- `open_app_room`"),),
    "room_invite_account": ((FLOW_DOC, "- `room_invite_candidates` (`{ roomId"),),
    "room_invitation_brief": ((FLOW_DOC, "- `room_invitation` (`{ roomId"),),
    "room_task_record": ((FLOW_DOC, "- `room_task_history` (`{ room_id }`)"),),
    "room_line": ((FLOW_DOC, "- `room_transcript`:"), (FLOW_DOC, "- `open_app_room`")),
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


@pytest.mark.parametrize("shape", sorted(_SHAPES))
def test_the_docs_name_every_shape_field(shape: str) -> None:
    """MUTATIONS: delete `more` from the history_update bullet's chatWait passage - red;
    delete `roundAnswer` from it - red; delete `readTo` from the room_transcript bullet - red;
    delete `resend_of` from the open_app_room bullet - red."""
    assert set(_SHAPE_DOC_ROWS) == set(_SHAPES)
    text = "\n".join(_row_text(doc, head) for doc, head in _SHAPE_DOC_ROWS[shape])
    missing = sorted(field for field in _SHAPES[shape]
                     if not re.search(rf"\b{re.escape(field)}\b", text))
    assert not missing, (
        f"the doc rows {[head for _, head in _SHAPE_DOC_ROWS[shape]]} of {shape} miss "
        f"{missing}; add each field to the row with what it carries")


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
    assert "Nine other events" in text, "the declared events are not counted as nine" + fix
    rows = [line for line in text.splitlines()
            if line.startswith("| `browser_interactive_state` |")]
    assert len(rows) == 1 and re.search(r"\bresumable\b", rows[0]), (
        f"{rows}: docs/EMBEDDING.md needs one browser_interactive_state row that names "
        "`resumable` (vaf/core/browser_interactive.py sends it)")


# ── the room frames ─────────────────────────────────────────────────────────

APP = ROOT / "vaf" / "cli" / "tui_app" / "app.py"


@pytest.mark.parametrize("shape", sorted(_INLINE_SHAPES))
def test_the_room_shapes_are_built_within_their_fields(shape: str) -> None:
    """Every object of a room shape, built inline where the frame is built (found from the
    frames down by `shape_literals`) or by the shape's builder, has only the shape's fields; the
    keys they all hold are exactly the ones the shape requires (`SHAPE_REQUIRED`), and together
    with the writers that add a key afterwards they build every field. MUTATIONS: add `"extra": 1`
    to the vote literal - red; drop `"choice"` from the ballot literal - red; drop `type` again for
    shapes in `_literal_keys` - red (room_worker); add a key to `_room_invitations`' literal without
    declaring it - red; append a literal with a new key in derive_room_presence - red;
    `out.update({})` back in `_line` - red (raises); `"mission": ""` in the Veyllo App room's
    `view` - red (always there then); `text` written after `_line`'s literal - red."""
    literals = list(shape_literals(shape, **_WALK))
    built = set()
    for rel, name in sorted(_SHAPE_BUILDERS.get(shape, ())):
        keys, _ = shape_builder_keys(rel, name)
        built |= keys
        assert not keys - _SHAPES[shape], (
            f"{rel} {name} builds {sorted(keys - _SHAPES[shape])} into {shape}, which the shape "
            "does not declare; declare it in PAYLOAD_SHAPES or drop it")
        literals += [(f"{rel} {name}", literal) for literal in shape_builder_literals(rel, name)]
    assert literals, f"anchor lost: no object of {shape} is built anywhere"
    for where, keys in literals:
        beyond = sorted(keys - _SHAPES[shape])
        assert not beyond, (
            f"{where}: a {shape} with {beyond}, which the shape does not declare; declare the "
            "field in PAYLOAD_SHAPES (vaf/harness/ws_protocol.py) and name it in the page's "
            "DeclaredShape type in the same change, or drop it")
        built |= keys
    _requires_what_all_build(shape, literals)
    for key, (rel, name) in sorted(_SHAPE_WRITERS.get(shape, {}).items()):
        assert key in _SHAPES[shape], f"_SHAPE_WRITERS names {key!r}, no field of {shape}"
        assert key in {k for _, k in _key_writes(_any_def(rel, name))}, (
            f"{rel} {name} no longer writes {key!r} into a {shape}; adapt _SHAPE_WRITERS")
        built.add(key)
    assert built == _SHAPES[shape], (
        f"{shape}: declared but built nowhere: {sorted(_SHAPES[shape] - built)}")


def _stores(func: ast.AST, name: str) -> list:
    """Every statement of `func` that binds `name`, as source text: an assignment (plain,
    annotated, augmented), a `for` or comprehension target, a `with ... as` target and a
    walrus."""
    found = []
    for node in ast.walk(func):
        targets = (node.targets if isinstance(node, ast.Assign)
                   else [node.target] if isinstance(node, (ast.AnnAssign, ast.AugAssign,
                                                           ast.For, ast.comprehension,
                                                           ast.NamedExpr))
                   else [node.optional_vars] if isinstance(node, ast.withitem)
                   and node.optional_vars is not None
                   else [])
        for target in targets:
            if any(isinstance(sub, ast.Name) and sub.id == name
                   and isinstance(sub.ctx, ast.Store) for sub in ast.walk(target)):
                found.append(node)
    return found


def test_the_presence_lists_come_from_derive_room_presence() -> None:
    """The member view's typing list and read positions are the two lists
    `derive_room_presence` builds and returns, so the literals the walk reads there are the
    only ones (`_PROVEN_LISTS`): in `_send_room_transcript`'s `_build` each name is bound only
    to `[]` (before the try and in its except) and by the one unpack of the derivation's
    result, and handed on only as the value of its field; the derivation returns exactly
    `typing, read_positions`. MUTATIONS: bind `typing = [{"peer": "x"}]` in `_build` - red;
    `typing.append(...)` there - red; `return read_positions, typing` - red."""
    transcript = _function(WEB_SERVER, "_send_room_transcript")
    builds = [node for node in ast.walk(transcript)
              if isinstance(node, ast.FunctionDef) and node.name == "_build"]
    assert len(builds) == 1, "anchor lost: _send_room_transcript's _build"
    build = builds[0]
    for name, field in (("typing", "typing"), ("read_positions", "readPositions")):
        bound = sorted(ast.unparse(node) for node in _stores(build, name))
        assert bound == sorted([f"{name} = []", f"{name} = []",
                                _spelled(
                                    "typing, read_positions = derive_room_presence(activity="
                                    "room.activity(), members=members, labels=labels, "
                                    "acting=acting, keys=typing_keys, busy_agent=busy_agent, "
                                    "now=_time.time())")]), bound
        loads = [node for node in ast.walk(build) if isinstance(node, ast.Name)
                 and node.id == name and isinstance(node.ctx, ast.Load)]
        literal = [node for node in ast.walk(build) if isinstance(node, ast.Dict)
                   and any(isinstance(k, ast.Constant) and k.value == field and v in loads
                           for k, v in zip(node.keys, node.values))]
        assert len(loads) == 1 and len(literal) == 1, (
            f"_build uses {name} beyond handing it on as the room's {field}: "
            f"{[ast.unparse(parent) for parent in loads]}")
    derive = _function(WEB_SERVER, "derive_room_presence")
    returns = [ast.unparse(node.value) for node in _own_returns(derive)]
    assert returns == ["(typing, read_positions)"], returns
    first, last = build.lineno, build.end_lineno
    proven = [where for owner, field in (("room_view", "typing"), ("room_view", "readPositions"))
              for where, form, _detail in shape_values(owner, field, **_WALK) if form == "proven"]
    assert proven and all(first <= int(where.rsplit(":", 1)[1]) <= last for where in proven), (
        f"a room object outside _build hands on a list named typing or read_positions "
        f"({proven}); the anchor proves only _build's")


def test_the_app_view_is_the_room_view_builder() -> None:
    """The Veyllo App room's frame spreads exactly what `view` (vaf/core/app_link/room.py)
    returned, so the scan reads that function's literal for it (`_PROVEN_SPREADS`):
    `_app_view` is bound once in `websocket_endpoint`, to `await asyncio.to_thread(
    app_room.view, user_scope_id)`, and only read after; `app_room` is bound there only by
    `from vaf.core.app_link import room as app_room`; the frame is exactly
    `{"type": "room_transcript", **_app_view}`. The scan credits a `**_app_view` spread
    anywhere in web_server.py with `view`'s keys, so the whole module is walked: the name is
    bound nowhere else (no binding of any form, no parameter) and spread nowhere else.
    MUTATIONS: `_app_view = dict(...)` before the spread - red; `{"type": "room_transcript",
    **_app_view, "x": 1}` - red; rebind `app_room` - red; `_app_view["room"]["x"] = 1` - red;
    a module-level `def _probe(secret)` that binds `_app_view` to its own literal and returns
    `{"type": "room_transcript", **_app_view}` - red; `with open(p) as _app_view:` or a
    walrus `(_app_view := ...)` in `websocket_endpoint` - red; each under `if
    cmd.get("debug"):` in `websocket_endpoint`: `match {...}: case _app_view:`, `case
    [*_app_view]`, `case {**_app_view}`, `from os import environ as _app_view`, `import os as
    _app_view`, `class _app_view(dict)`, `def _app_view()` - red; `_room_obj =
    _app_view["room"]; _room_obj["scope"] = user_scope_id` - red."""
    endpoint = _function(WEB_SERVER, "websocket_endpoint")
    module = _tree(WEB_SERVER)
    inside = {id(node) for node in ast.walk(endpoint)}
    # Every binding of the name in the module, of any form (`name_bindings`, the rule a
    # followed builder's name obeys too), and every spread of it.
    bindings = name_bindings(module, "_app_view")
    assert len(bindings) == 1 and id(bindings[0][0]) in inside, (
        f"{WEB_SERVER} binds _app_view {len(bindings)} times "
        f"({[text for _node, text in bindings]}), expected once, in websocket_endpoint: the "
        "scan reads every spread of the name as view's result")
    module_spreads = [node for node in ast.walk(module) if isinstance(node, ast.Dict)
                      and any(key is None and isinstance(value, ast.Name)
                              and value.id == "_app_view"
                              for key, value in zip(node.keys, node.values))]
    assert len(module_spreads) == 1 and id(module_spreads[0]) in inside, (
        f"{WEB_SERVER} spreads _app_view at lines "
        f"{[node.lineno for node in module_spreads]}, expected once, in websocket_endpoint")
    bound = [ast.unparse(node) for node in _stores(endpoint, "_app_view")]
    assert bound == ["_app_view = await asyncio.to_thread(app_room.view, user_scope_id)"], bound
    parents = {child: parent for parent in ast.walk(endpoint)
               for child in ast.iter_child_nodes(parent)}
    spreads, other = [], []
    for node in ast.walk(endpoint):
        if not (isinstance(node, ast.Name) and node.id == "_app_view"
                and isinstance(node.ctx, ast.Load)):
            continue
        parent = parents.get(node)
        if isinstance(parent, ast.Dict) and None in parent.keys and node in parent.values:
            spreads.append(ast.unparse(parent))
        elif not (isinstance(parent, ast.Subscript) and parent.value is node
                  and isinstance(parent.slice, ast.Constant)):
            other.append(ast.unparse(parent))
    assert spreads == ["{'type': 'room_transcript', **_app_view}"], spreads
    assert not other, f"websocket_endpoint uses _app_view beyond reading it: {other}"
    # Its reads, pinned as written with the expression around each: a part of the view bound
    # to another name (`r = _app_view["room"]`) could be changed through that name before the
    # spread, where no check of `_app_view` itself looks.
    reads = []
    for node in ast.walk(endpoint):
        if not (isinstance(node, ast.Name) and node.id == "_app_view"
                and isinstance(node.ctx, ast.Load)):
            continue
        chain = node
        while isinstance(parents.get(chain), ast.Subscript) and parents[chain].value is chain:
            chain = parents[chain]
        if chain is node:
            continue  # the spread, pinned above
        around = parents.get(chain)
        if isinstance(around, ast.comprehension):
            around = parents.get(around)
        reads.append(ast.unparse(around))
    assert sorted(reads) == sorted([
        "not _app_view['room']['appRoom']['devices']",
        "(float(m.get('ts') or 0) for m in _app_view['messages'])"]), (
        f"websocket_endpoint reads the app view as {sorted(reads)}; read it only where the "
        "anchor pins it, never through a name of its own")
    # No store into it and no method called on it, at any depth.
    changes = [ast.unparse(node) for node in ast.walk(endpoint)
               if (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store)
                   and ast.unparse(node).startswith("_app_view"))
               or (isinstance(node, ast.Attribute)
                   and ast.unparse(node.value).startswith("_app_view"))]
    assert not changes, f"websocket_endpoint changes the app view in place: {changes}"
    imports = [ast.unparse(node) for node in ast.walk(endpoint)
               if isinstance(node, (ast.Import, ast.ImportFrom))
               and any((alias.asname or alias.name.split(".")[0]) == "app_room"
                       for alias in node.names)]
    assert imports == ["from vaf.core.app_link import room as app_room"], imports
    rebound = [ast.unparse(node) for node in _stores(endpoint, "app_room")]
    assert not rebound, f"websocket_endpoint binds app_room again: {rebound}"


# The places `_build` of vaf/core/app_link/room.py puts a line into its lists, as written.
_APP_LINE_PUTS = sorted([
    "deferred.append((turn, seq, ts, len(deferred), line))",
    "lines.append(((ts, seq, 0, 0), line))",
    "lines.append(((ts, seq, 0, 0), line))",
    "lines.append(((created, 3000000 + order, 0, 0), _note(...)))",
    "lines.append((key, line))",
])


def test_the_app_room_lines_come_from_their_builder() -> None:
    """Every line of the Veyllo App room is made by `_line` (`_SHAPE_BUILDERS`), and the
    functions between it and the frame pass the lines on unchanged: `transcript` hands on
    copies of the projection's tail, `_projection` caches `_build`'s list sliced and nothing
    else, and in `_build` a line is bound only to None, `_line(...)` or `_note(...)` (which
    returns `_line(...)`), the only places a line is put are the pinned appends, the only dict
    literal is `labels` and the only key written into a line is `resent` (`_SHAPE_WRITERS`).
    `_line`'s own keys are read by test_the_room_shapes_are_built_within_their_fields, which
    raises on an `out.update(...)` there. MUTATIONS: `line = {"id": lid}` in `_build` - red;
    `return [line for line in tail]` without the copy - red; a second key write
    `line["x"] = 1` - red."""
    transcript = _function(ROOM_PY, "transcript")
    returns = [ast.unparse(node.value) for node in _own_returns(transcript)]
    assert returns == ["[]", "[dict(line) for line in tail[-max(1, min(int(limit), "
                             "TRANSCRIPT_LIMIT)):]]"], returns
    assert [ast.unparse(node) for node in _stores(transcript, "tail")] == [
        _spelled("tail, _summary = _projection(scope, username)")]
    projection = _function(ROOM_PY, "_projection")
    assert [ast.unparse(node) for node in _stores(projection, "lines")] == [
        "lines = _build(scope, username, sids, pending)"]
    assert [ast.unparse(node) for node in _stores(projection, "tail")] == [
        "tail = lines[-TRANSCRIPT_LIMIT:]"]
    assert sorted(ast.unparse(node.value) for node in ast.walk(projection)
                  if isinstance(node, ast.Return)) == ["(hit[1], hit[2])", "(tail, summary)"]
    assert [ast.unparse(node) for node in ast.walk(projection)
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store)] == [
        "_cache[scope, username]"]
    build = _function(ROOM_PY, "_build")
    notes = [node for node in ast.walk(build)
             if isinstance(node, ast.FunctionDef) and node.name == "_note"]
    assert len(notes) == 1 and all(_builder_name(ret.value) == "_line"
                                   for ret in ast.walk(notes[0]) if isinstance(ret, ast.Return))
    for node in _stores(build, "line"):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            value = node.value
            ok = ((isinstance(value, ast.Constant) and value.value is None)
                  or _builder_name(value) in ("_line", "_note"))
        else:
            ok = ast.unparse(node.iter) in ("lines", "deferred")
        assert ok, f"_build binds line to {ast.unparse(node)[:100]}; build a line with _line"
    puts = sorted(
        f"{ast.unparse(node.func.value)}.{node.func.attr}("
        + (ast.unparse(node.args[0]).replace(ast.unparse(node.args[0].elts[-1]), "_note(...)")
           if _builder_name(node.args[0].elts[-1] if isinstance(node.args[0], ast.Tuple)
                            else None) == "_note" else ast.unparse(node.args[0])) + ")"
        for node in ast.walk(build) if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute) and node.func.attr in ("append", "extend",
                                                                        "insert")
        and ast.unparse(node.func.value) in ("lines", "deferred"))
    assert puts == _APP_LINE_PUTS, puts
    dicts = [ast.unparse(node)[:60] for node in ast.walk(build)
             if isinstance(node, ast.Dict) and node.keys]
    assert len(dicts) == 1 and dicts[0].startswith("{PERSON: 'You'"), dicts
    copies = [ast.unparse(node)[:60] for node in ast.walk(build)
              if isinstance(node, ast.DictComp) or _builder_name(node) == "dict"]
    # The one dict comprehension maps each session to its forgotten credentials.
    assert copies == ["{sid: _forgotten(sid) for sid in sids}"], (
        f"_build copies a line ({copies}); build it with _line")
    writes = sorted(_key_writes(build), key=str)
    assert writes == sorted([("line", "resent"), ("turn_anchor", None),
                             ("turn_anchor", None)], key=str), writes
    updates = [ast.unparse(node) for node in ast.walk(build) if isinstance(node, ast.Call)
               and isinstance(node.func, ast.Attribute) and node.func.attr == "update"]
    assert not updates, updates


def test_the_terminal_reads_declared_room_line_fields() -> None:
    """The terminal app shows the Veyllo App room from `transcript` itself (`_show_app_room`,
    `_app_room_badge`, `_app_room_delivery`): each field it reads of a line is a `room_line`
    field. MUTATION: read `line.get("from")` in `_app_room_badge` - red."""
    reads = (_name_reads(APP, "_show_app_room", "line")
             | _param_reads(APP, "_app_room_badge", 0)
             | _param_reads(APP, "_app_room_delivery", 0))
    assert reads <= _SHAPES["room_line"], (
        f"vaf/cli/tui_app/app.py reads {sorted(reads - _SHAPES['room_line'])} of a Veyllo App "
        "room line, which `_line` (vaf/core/app_link/room.py) never builds; declare and build "
        "the field, or stop reading it")
    assert reads == {"code", "kind", "label", "pending", "reason", "resent", "state", "text",
                     "toLabel", "ts"}, f"anchor lost: the terminal's line reads {sorted(reads)}"


# Synthetic functions for the inline walk's list forms: what `shape_values` reads, and the
# forms it refuses with the line.
_WALK_ROWS = {
    "accumulator": ("def f(xs):\n    out = []\n    for x in xs:\n        out.append({'a': x})\n"
                    "    out.sort(key=len)\n    return {'type': 'k', 'items': out[:3]}\n", True),
    "comprehension": ("def f(xs):\n    return {'type': 'k', 'items': [{'a': x} for x in xs "
                      "if x][:2]}\n", True),
    "conditional": ("def f(c):\n    return {'type': 'k', 'items': [{'a': 1}] if c else []}\n",
                    True),
    "extend": ("def f(xs):\n    out = []\n    out.extend(xs)\n    return {'type': 'k', "
               "'items': out}\n", False),
    "augmented": ("def f(xs):\n    out = []\n    out += xs\n    return {'type': 'k', "
                  "'items': out}\n", False),
    "handed to a call": ("def f(xs):\n    out = []\n    g(out)\n    return {'type': 'k', "
                         "'items': out}\n", False),
    "bound twice": ("def f(xs):\n    out = []\n    out = list(xs)\n    return {'type': 'k', "
                    "'items': out}\n", False),
    "copy": ("def f(xs):\n    return {'type': 'k', 'items': list(xs)}\n", True),
    "attribute": ("def f(s):\n    return {'type': 'k', 'items': s.items}\n", False),
}


@pytest.mark.parametrize("case", sorted(_WALK_ROWS))
def test_the_inline_walk_reads_and_refuses(case: str) -> None:
    """MUTATIONS, each in tests/_page_frames.py: accept every load of an accumulator in
    `_accumulator` - the extend and handed-to-a-call rows go red (`+=` and a second binding
    are stores and stay refused); drop the constant-slice unwrap - the accumulator and
    comprehension rows go red (raise)."""
    import _page_frames as pf

    src, accepted = _WALK_ROWS[case]
    tree = ast.parse(src)
    parents = {child: parent for parent in ast.walk(tree)
               for child in ast.iter_child_nodes(parent)}
    site = next(node for node in ast.walk(tree) if isinstance(node, ast.Dict)
                and any(isinstance(k, ast.Constant) and k.value == "items" for k in node.keys))
    value = site.values[[k.value for k in site.keys].index("items")]
    walk = pf._Walk(frozenset({"thing"}), {}, {})
    pf._walk_value(walk, "k", "items", "thing[]", value, "m.py", tree, parents)
    if case == "copy":
        # A call of a plain name is the list builder's call; the guard checks the name.
        assert not walk.problems and {f for _, f, _ in walk.records[("k", "items")]} == {"call"}
    elif accepted:
        assert not walk.problems, walk.problems
        assert {form for _, form, _ in walk.records[("k", "items")]} <= {"literal", "empty"}
    else:
        assert walk.problems, f"{case}: the walk accepted a list it cannot read"


# The page's type of each room shape: the page stores a room view whole, so each object it holds
# is typed against its shape (`DeclaredShape`, web/lib/wsProtocol.ts).
_PAGE_SHAPE_TYPES = {
    "room_view": "RoomView", "room_member": "RoomMember", "room_invited": "RoomInvited",
    "room_typing": "RoomTyping", "room_read_position": "RoomReadPosition",
    "room_worker": "RoomWorker", "room_task": "RoomTask", "room_vote": "RoomVote",
    "room_ballot": "RoomBallot", "room_invitation_entry": "RoomInvitation",
    "app_room_state": "AppRoomState", "room_line": "RoomMessage",
    "room_invite_account": "RoomInviteAccount", "room_invitation_brief": "RoomInvitationBrief",
    "room_task_record": "RoomHistoryRow",
}
# What each room branch hands to its state, as written.
_PAGE_HANDOVERS = {
    "room_transcript": ["if (wanted && data.room) {",
                        "setRoomView({ room: data.room, messages: data.messages || [] });"],
    "room_invite_candidates": ["accounts: Array.isArray(data.accounts) ? data.accounts : [],"],
    "room_invitation": ["setRoomInvitationText(data.invitation || null);"],
    "room_task_history": ["setRoomHistory(Array.isArray(data.tasks) ? data.tasks : []);"],
}


def test_the_stored_room_objects_are_declared_shapes() -> None:
    """Each room shape has one page type written `DeclaredShape<'<shape>', {...}>`, a nested
    field in it is typed with its child's page type (a list as `<Type>[]`, one object as
    `<Type> | null`), each branch hands the frame's field to its state as pinned, and the
    states are typed with these types: so a field VAF sends that the page's type does not
    name, or one it names that VAF does not send, fails `npm run build` (TS2344).
    MUTATIONS: turn RoomVote back into `NonNullable<RoomView['votes']>[number]` - red; remove
    `&& data.room` - red (and the build fails); type `members_list` inline again - red."""
    assert set(_PAGE_SHAPE_TYPES) == _INLINE_SHAPES
    page = PAGE.read_text(encoding="utf-8")
    for shape, name in sorted(_PAGE_SHAPE_TYPES.items()):
        head = f"type {name} = DeclaredShape<'{shape}', {{"
        assert page.count(head) == 1 and page.count(f"DeclaredShape<'{shape}',") == 1, (
            f"web/app/page.tsx does not type the {shape} it stores exactly once as `{head}`")
        assert len(re.findall(rf"\btype {name}\b", page)) == 1, f"a second type {name}"
    for shape, inner in sorted(_SHAPE_NESTED.items()):
        if shape not in _PAGE_SHAPE_TYPES:
            continue
        text = _function_text(PAGE, f"type {_PAGE_SHAPE_TYPES[shape]} = DeclaredShape<'{shape}', {{")
        for field, ref in sorted(inner.items()):
            child = _PAGE_SHAPE_TYPES[ref.removesuffix("[]")]
            line = f"{field}?: {child}[];" if ref.endswith("[]") else f"{field}?: {child} | null;"
            assert line in text, (
                f"web/app/page.tsx types {shape}.{field} without its shape's type; write `{line}`")
    assert "NonNullable<RoomView[" not in page, "a room type is an alias of RoomView again"
    for kind, lines in sorted(_PAGE_HANDOVERS.items()):
        branch = _code_text(_branch_of(kind))
        for line in lines:
            assert line in branch, f"the {kind} branch no longer reads `{line}`"
    for state in ("useState<{ room: RoomView; messages: RoomMessage[] } | null>(null)",
                  "useState<RoomHistoryRow[]>([])",
                  "accounts: Array<RoomInviteAccount>;",
                  "useState<RoomInvitationBrief | null>(null)"):
        assert page.count(state) == 1, f"web/app/page.tsx no longer types a room state as {state}"
