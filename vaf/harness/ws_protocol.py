# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""VAF's /ws protocol, version 1: every message type on both sides, the error codes, and the
gate every frame of a browser passes before the handler dispatches on it. And the few HTTP
routes a page needs beside the socket (``HTTP_ROUTES``), under the same version.

The table, in one place:

* ``CLIENT_TYPES``: what ``websocket_endpoint`` in vaf/harness/web_server.py dispatches on.
* ``SERVER_TYPES``: what the server and VAF's modules send to a browser, made of the port's
  vocabulary (``vaf.UI_EVENT_TYPES`` minus ``NOT_ON_THE_WIRE``, the agent events the web
  listener turns into frames; the one port-only member is ``coder_output``) and
  ``SERVER_OWN_TYPES`` (the frames the server builds itself: answers,
  lists, the voice and speech lanes, the greeting).
* ``ERROR_CODES``: the ``code`` of every ``{"type": "error"}`` frame, beside its ``message``
  text, and of every answer frame the server builds with an ``error`` text (``skill_error``,
  ``stt_error``, ``create_automation_result`` and the like), beside that text. One table for
  both: a code means the same in every frame. A client decides by the code; the text is for a
  person and may be reworded. An error frame also names the client type it answers
  (``command``), except the gate's two answers, which never echo what they refused.
* ``PROTOCOL_VERSION``: sent in the first frame of every connection (``auth_state``,
  ``protocolVersion``), and answered by ``GET /api/version`` and ``GET /api/auth/needs-setup``.
  The version rule: it goes up only for a break, a type or a field a client reads removed or
  renamed, or a field whose meaning changed, and what ``HTTP_ROUTES`` names for a route. A new
  type, a new optional field or a new error code keeps it, and so does a change of whose a key
  inside ``config`` is or who may write it: those are settings, not fields. Every change of the
  types, the version or the codes, breaking or not, changes the digest of
  tests/fixtures/wire_contract/ws_types.json and so needs a CHANGELOG line (scripts/wire_contract.py).
* ``STEP_LIST_SOURCE_WORDS``: the speakers of a ``new_log`` line the web UI shows in a chat's
  live step line. A line is a step line when its ``source`` CONTAINS one of the words. The
  words are no type and no field, so they are not part of the snapshot's digest; they reach
  the page through the generated TypeScript, which is compared byte for byte.
* ``PAYLOAD_FIELDS``: the payload fields of the frames a page rebuilds field by field or
  stores whole (the room frames), the read-only union of three declarations, each value the
  source's own set, not a copy: the framework's live views (``VAF_LIVE_VIEW_FIELDS``,
  vaf/core/progress.py: ``coder_state``, ``research_state``, ``document_state``,
  ``librarian_state``, ``browser_state``, ``learn_state``, ``browser_frame_update``,
  ``browser_step_update``, ``subagent_update``, ``browser_interactive_state``), the
  framework's events (``VAF_EVENT_FIELDS``, vaf/core/agent_events.py: ``gate_required``,
  ``model_download_progress``, ``model_download_done``, ``speaker_confirm_pending``, the
  Workflow Runtime panel's ``workflow_start``, ``workflow_update``, ``workflow_output_stream``,
  ``workflow_done``, and the task queue's ``turn_left_queue``), whose producers are the
  framework's own, and the frames the server
  builds itself (``SERVER_OWN_PAYLOAD_FIELDS``: ``chat_queued``, ``maintenance_progress``,
  ``workflow_run_state``, ``workflow_error``, the four waiting places ``chat_wait``,
  ``stt_wait``, ``voice_call_wait`` and ``document_preview_wait``, ``history_update``, and the
  four room frames ``room_transcript``, ``room_invite_candidates``, ``room_invitation`` and
  ``room_task_history``). Generated into the TypeScript, where the web UI's state types are
  checked against it and the frame type of its /ws listeners (``ServerFrame``) is built from
  it, and recorded in the snapshot, so a removed field is a break by the version rule and is
  reported as one.
* ``PAYLOAD_SHAPES``, ``PAYLOAD_NESTED`` and ``SHAPE_NESTED``: the declared nested objects of
  those frames, from two sources: the framework's live views' (``VAF_LIVE_VIEW_SHAPE_TYPES``,
  vaf/core/progress.py: the files, commits, tasks, sections, sources, drives, steps and the
  rest of a Sub-Agent window) and the server's own frames' (``SERVER_OWN_SHAPE_TYPES``, here).
  A shape is the field set of one object, by shape name (``chat_wait_place``,
  the place of a queued chat turn; ``history_message``, one element of a chat's transcript,
  with its ``history_image`` and ``history_file`` lists; and the room shapes: ``room_view``,
  the room object of ``room_transcript`` with its members, invitation, typing list, read
  positions, workers, tasks, votes and ballots, invitations and the Veyllo App room's
  ``app_room_state``, ``room_line``, one line of a room, ``room_invite_account``,
  ``room_invitation_brief`` and ``room_task_record``). A nesting names the frame field
  (``PAYLOAD_NESTED``) or the shape's field (``SHAPE_NESTED``) that holds a shape reference:
  ``<shape>``, an object of the shape or null (``history_update.chatWait``), or
  ``<shape>[]``, a list of objects of the shape (``history_update.messages``,
  ``history_message.images``). Recorded in the snapshot (``payload_shapes``,
  ``payload_nested``, ``shape_nested``), so a removed nested field or a changed container is a
  break too, and generated into the TypeScript, where a /ws listener's frame type gives a
  nested field its shape, its list or null.
* ``SHAPE_REQUIRED``: the fields every object of a shape carries, whichever builder made it: the
  ones whose value type has no trailing ``?`` in the two shape tables. Recorded in the snapshot
  (``shape_required``), so a field that may newly be missing is a break and one that is newly
  always there is not, and generated into the TypeScript, where a field that may be missing is
  optional (``ShapeValueTypes``, ``ShapeObject``).
* ``ROUTING_KEYS``: the stamps the web interface and the server write into a frame beside its
  payload, the chat (``sessionId``) and the room (``roomId``) it belongs to. Recorded in the
  snapshot (``routing_keys``), so a removed one is a break, and generated into the
  TypeScript as an optional key of every frame type.
* ``PAYLOAD_FIELD_TYPES``, ``PAYLOAD_SHAPE_TYPES`` and ``VALUE_TYPE_NAMES``: the value type of
  every declared field, the source the field sets and the nestings above are derived from. A
  frame's types are the read-only union of the framework's (``VAF_LIVE_VIEW_FIELD_TYPES``,
  ``VAF_EVENT_FIELD_TYPES``) and the server's own (``SERVER_OWN_PAYLOAD_FIELD_TYPES``), a shape's
  the union of ``VAF_LIVE_VIEW_SHAPE_TYPES`` and ``SERVER_OWN_SHAPE_TYPES``. A plain field's
  value type is a string of the grammar written at ``VALUE_TYPE_NAMES`` (``str``, ``int``,
  ``float``, ``bool``, ``list``, ``dict``, ``null``, a quoted literal, and ``json`` for a value
  passed on as stored), a nested field's is its shape reference; the ``?`` of a shape table is
  resolved into ``SHAPE_REQUIRED`` and is in none of these tables. Recorded in the snapshot
  (``payload_value_types``, ``shape_value_types``), so a removed or changed value type is a
  break, and generated into the TypeScript (``PayloadValueTypes``, ``ShapeValueTypes``), where a
  /ws listener's frame type gives every plain declared field its value type.

* ``CHAT_FRAME_FIELD_TYPES``, ``CHAT_SHAPE_TYPES`` and ``CLIENT_FIELD_TYPES``: the fields of the
  other frames a chat page handles, of a row of its chat list, and of the frames it sends, in
  the same grammar (``sessionId`` beside a server frame stays a routing key; a client frame's is
  a field, because the client chooses it). With ``PAYLOAD_FIELD_TYPES`` they are what somebody
  who builds a web interface needs (docs/BUILD_YOUR_OWN_UI.md is written from them and compared
  with them). Recorded in the snapshot (``chat_frame_value_types``, ``chat_shape_value_types``,
  ``chat_shape_required``, ``client_value_types``), so a removed or changed field is a break.

* ``HTTP_ROUTES``: the HTTP routes docs/BUILD_YOUR_OWN_UI.md names, each with the fields a page
  sends (``sends``, a query's or the JSON body's), the fields it reads in the answer
  (``answers``) and the ``code`` of a failure it decides by (``codes``), in the same grammar; a
  trailing ``?`` says that the field may be missing. One number for both halves, because a page
  needs both: ``PROTOCOL_VERSION`` goes up when a listed route, a field or a code goes, is
  renamed or changes its type or meaning, when a field of an answer that was always there may be
  missing, and when a field has to be sent that did not. A new route, a new field of an answer
  and a new optional field to send keep it. Every other route under ``/api`` serves VAF's own
  interface: recorded in the snapshot's openapi.json, changed with a changelog line only.
  Recorded in the snapshot (``http_routes``), compared with the page
  (tests/test_build_your_own_ui_doc.py) and with what the server really answers
  (tests/test_http_routes_promised.py).

What ties the table to the code (tests/test_ws_protocol.py): ``CLIENT_TYPES`` equals what the
snapshot's extractor reads off the handler's if/elif chain; ``SERVER_TYPES`` holds every type
the web UI's listeners handle that something sends, every frame literal of the two web modules
and every literal frame type at a web sink call anywhere in vaf/, and every own type is a
string constant somewhere in vaf/ (no dead entry); every error frame of web_server.py is built
by ``error_frame`` with a literal registered code and names its ``command``; every answer
frame of web_server.py with an ``error`` text carries a registered ``code``, non-null exactly
when the text is. The registry declares, the snapshot
measures, the test ties them. web/lib/wsProtocol.ts is generated from this module
(``scripts/wire_contract.py --write``); the protocol doc is the "Message Types" section of
docs/web-ui/WEBUI_WEBSOCKET_FLOW.md.

Named boundary of ``CHAT_FRAME_FIELD_TYPES``: it is no part of ``PAYLOAD_FIELDS`` and is not
generated into the TypeScript. Merged into it, VAF's own page fails to compile in 13 places
(measured), and the producer guard, which reads literals, cannot tie these frames to the code:
some are published from a variable and ``error`` equals unrelated constants all over vaf/. What
ties them is a run: tests/test_own_web_ui.py reads what a real server and runner send to a chat
page and compares every key and value with the tables; tests/test_ws_protocol.py compares
``CLIENT_FIELD_TYPES`` with the keys the handler reads.

Named boundaries: the payload fields of a type (``PAYLOAD_FIELDS``) are declared only for the
frames a page rebuilds field by field whose producers build literal payloads, or spread the
result of a builder the guard follows (``_wait_place`` and ``_session_activity`` in
web_server.py), or, for ``browser_interactive_state``, spread the lease manager's verdict in
the server's direct reply, which its anchor proves is built by ``lease_state``, or, for the
Veyllo App room's ``room_transcript``, spread the app room's view, which its anchor proves is
built by ``view`` in vaf/core/app_link/room.py, and, as speaker words, for ``new_log``; every
other type's fields are described in the doc. The
nested objects of ``history_update`` are declared: ``chatWait``, and the elements of
``messages`` with their images and files, each built by one builder in
web_server.py (``_stored_entry``, ``_round_entry`` and ``_prompt_entry`` for an element,
``_projected_image`` for an image, ``_file_chip`` for a file) that
tests/test_frame_payload_fields.py reads. The room frames are declared, and their objects are
read as literals where they are built: in the member view (``_send_room_transcript``), the door
(``_room_door_payload``), the candidates and the task record in web_server.py, in the app
room's view in vaf/core/app_link/room.py (``view``, read through the spread of its result that
the guard's anchor proves), and in ``derive_room_presence`` for the typing list and the read
positions (through their anchor); a worker card is built by ``_worker_card_entry`` and a line
of the Veyllo App room by ``_line`` in vaf/core/app_link/room.py. The values a room passes on as
its store or its folds hold them are plain fields, not shapes: a line's ``to`` and ``files``, a
member's ``card`` and ``can``, a task's ``progress``, a vote's ``tally``, ``options`` and
``waitingFor``, and the app room's ``sessions``. The room view is the harness's display
projection of ``vaf.core.a2a.room.Room`` (the terminal renders rooms from ``Room.transcript``
and ``describe_room_entry``, not from this shape), and this one projection is its only one; a
second surface that renders the room view moves its projection into vaf/core beside ``Room``.
The Veyllo App room's line has two readers, the web view and the terminal app
(``vaf/cli/tui_app/app.py``, which reads ``transcript`` itself), and its builder already sits in
vaf/core; its declaration lives here with the wire's, where the two kinds of room share one
line shape, and a reader outside the wire beside the terminal would move it beside
``transcript``. The transcript element is the harness's display projection of the framework's stored
``vaf.core.session.Message`` (renamed tool fields, the turn id and the images lifted out of the
metadata, the rounds laid out, the created files attached), and this one projection is its only
one; a second surface that projects this element moves the projection into vaf/core beside
``Message``. A framework live view's nested shapes sit beside ``VAF_LIVE_VIEW_FIELDS`` in
vaf/core, where their objects are built, and a framework table names only those; ``PAYLOAD_SHAPES``
is the union of the two, as ``PAYLOAD_FIELDS`` is. The value types are declared, so a read of a
declared number as text fails to compile. These stay ``WireValue``: the routing keys (typed
``string``, the page's routing code gave 18 compile errors, on keys whose presence depends on the
lane), every field of an undeclared frame, a ``json`` value, and what a ``list`` or a ``dict``
holds: the lists of text (``sectionsHtml`` twice, ``browser_state.history``,
``gate_required.command_categories``, ``model_download_done.models``), ``coder_state.diffs`` (a
map from file name to diff text, which the grammar has no form for), ``workflow_start.steps``
(the page keeps a step as its own store's state, with fields of the client) and
``subagent_step.actions``, which every producer sends empty. Passed on uncoerced, as their
source holds them, and named beside their tables: values of the model's document plan (its
document type and a section's title are text or null, and the repair does not coerce another
value the model wrote), of the configuration (the Sub-Agent window's model and provider, text or
null, because a settings save stores a null as sent), of a stored message and its metadata, of a
room's manifest and of its members' own files; the last three are declared as VAF writes them,
and only a file edited by hand holds another type. Every declared field may be
absent from a frame: a masking failure sends an empty payload, and the sub-agent bridge drops a
null value. Neither happens inside an object of a shape, so there the declaration says which
fields may be missing (``SHAPE_REQUIRED``), with two boundaries. The masking replaces a credential
in a key's name too (``_hidden_copy`` in vaf/core/forget_secrets.py: a forgotten value, or a typed
one that is no plain word), so when a key's name contains one, a key every builder writes is
missing. And a reference without ``[]`` is "an object or null" for each
of its 8 fields, although 5 of them (``coder_state.git``, ``room_transcript.room``,
``room_invitation.invitation``, ``room_view.appRoom``, ``room_view.invited``) never hold null: the
key itself may be missing in all of these, so a reader needs its guard either way. The frames whose
``reason`` is already a token (``context_restore``, ``learn_denied``, ``regenerate_refused``,
``sidebar_documents_denied``, ``document_preview_busy``, ``tts_state``, and
``voice_turn_end``/``voice_call_started``, which refuse nothing) keep that token and carry no
``code``, because a second name for the same answer would add nothing a client can decide on; the
``error`` of a ``mcp_server_test_result`` the server built from a connection test it carried out is
that test's result, not a refusal; a type is registered once, not per direction of a reply.

Harness, not framework: /ws is VAF's product wire. A stranger's own harness never speaks it;
a stranger's own UI against VAF's server does, and reads this table through the doc and the
generated TypeScript. Stdlib, the ``vaf`` facade, ``vaf.core.progress`` (stdlib-only at
import) and ``vaf.core.agent_events`` (which the facade already imports) only, so the
generator's child can import it without the web server.

The step-list words are harness, not framework, for the same reason: the framework's speaker is
free text (``vaf.core.narration``), its terminal printer and the terminal app show every
speaker, and the one consumer of a set of shown speakers is VAF's own page. A stranger's UI
gets every line with its speaker and decides for itself (docs/EMBEDDING.md, ``new_log``).
"""
from __future__ import annotations

import json
import re
from types import MappingProxyType
from typing import Any, Dict, Mapping, Optional, Tuple

from vaf import UI_EVENT_TYPES
from vaf.core.agent_events import VAF_EVENT_FIELD_TYPES, VAF_EVENT_FIELDS
from vaf.core.progress import (VAF_LIVE_VIEW_FIELD_TYPES, VAF_LIVE_VIEW_FIELDS,
                               VAF_LIVE_VIEW_SHAPE_TYPES)

PROTOCOL_VERSION = 1

# The types the browser may send. A frame whose type is not here is answered `unknown_type`
# and never reaches the handler's chain.
CLIENT_TYPES = frozenset({
    "accept_room_invite", "add_trusted_source", "approve_thinking_workspace_handoff",
    "artifact_edit", "browser_interactive_start", "browser_interactive_stop",
    "cancel_model_download", "cast_room_vote", "chat", "close_room",
    "contact_reply_decision", "create_automation", "create_automation_note",
    "create_automation_todo", "create_custom_tool", "create_mcp_server", "create_skill",
    "create_trusted_category", "create_workflow", "decline_room_invite",
    "delete_automation", "delete_automation_note", "delete_automation_todo",
    "delete_custom_tool", "delete_mcp_server", "delete_room", "delete_session",
    "delete_skill", "delete_trusted_category", "delete_workflow", "download_model",
    "gate_response", "get_api_models", "get_automation_notes", "get_automation_todos",
    "get_automations", "get_autosuggest", "get_config", "get_custom_tool_source",
    "get_custom_tool_users", "get_maintenance_status", "get_mcp_servers",
    "get_model_preview", "get_models", "get_notifications", "get_sessions",
    "get_skill_source", "get_skills", "get_thinking_workspace_handoffs", "get_tools",
    "get_trusted_sources", "get_workflow_run_state", "get_workflows", "hide_session",
    "invite_account", "kick_peer", "learn_document_cancel", "learn_document_start",
    "load_session", "new_session", "open_app_room", "open_room", "process_audio",
    "regenerate_last_reply", "reject_thinking_workspace_handoff", "remove_trusted_source",
    "rename_room", "rename_session", "restore_context", "revoke_room_invite",
    "room_invitation_text",
    "room_invite_agent", "room_invite_candidates", "room_react", "room_say",
    "room_task_history", "room_typing", "save_config", "set_room_agent_mode",
    "set_sidebar_documents", "speak", "speaker_confirm_reply", "speaker_enroll_abort",
    "speaker_enroll_finalize", "speaker_enroll_round", "speaker_enroll_speak",
    "speaker_enroll_start", "speaker_profile_delete", "speaker_profile_get",
    "stop_generation", "stop_speech", "test_mcp_server", "update_automation",
    "update_automation_todo", "update_custom_tool", "update_custom_tool_permissions",
    "update_mcp_server", "update_skill", "update_skill_permissions", "update_workflow",
    "upload_skill", "voice_call_chunk", "voice_call_end", "voice_call_reset",
    "voice_call_speak", "voice_call_start", "voice_call_turn",
})

# The port's member that is no frame: `coder_output` is the coder's display for a terminal (the
# browser's Sub-Agent window has `coder_state`), and nothing is sent for it.
NOT_ON_THE_WIRE = frozenset({"coder_output"})
PORT_FRAME_TYPES = UI_EVENT_TYPES - NOT_ON_THE_WIRE

# The frames the server and VAF's modules build themselves, outside the port's vocabulary.
SERVER_OWN_TYPES = frozenset({
    "api_models_list", "artifact_update", "attachment_index_cancelled",
    "attachment_index_error", "attachment_indexed", "attachment_indexing", "auth_state",
    "automation_notes_list", "automation_todos_list", "automations_list",
    "autosuggest_result", "chat_queued", "chat_wait", "config_saved", "config_update",
    "contact_reply_result", "context_restore", "create_automation_note_result",
    "create_automation_result",
    "create_automation_todo_result", "custom_tool_created", "custom_tool_deleted",
    "custom_tool_error", "custom_tool_permissions_updated", "custom_tool_source",
    "custom_tool_updated", "custom_tool_users", "delete_automation_note_result",
    "delete_automation_result", "delete_automation_todo_result", "document_preview_busy",
    "document_preview_wait", "error", "gate_decision", "gate_expired", "gate_required",
    "generation_stopped", "history_update", "learn_denied", "learn_started", "live_replay",
    "maintenance_progress", "mcp_server_deleted", "mcp_server_error", "mcp_server_saved",
    "mcp_server_test_result", "mcp_servers", "model_preview", "models_list",
    "notifications_list", "regenerate_refused", "room_invitation",
    "room_invite_candidates", "room_task_history", "room_transcript",
    "session_delete_result", "session_list", "sidebar_documents_denied",
    "sidebar_documents_restored", "skill_created", "skill_deleted", "skill_error",
    "skill_permissions_updated", "skill_source", "skill_updated", "skills_list",
    "speaker_confirm_result", "speaker_enroll_aborted", "speaker_enroll_round_result",
    "speaker_enroll_started", "speaker_enroll_tts", "speaker_profile", "state_full",
    "stt_error", "stt_result", "stt_wait", "tasks_update",
    "thinking_workspace_handoff_result", "thinking_workspace_handoffs_list", "tools_list",
    "trusted_source_updated", "trusted_sources_list", "tts_audio", "tts_state",
    "update_automation_result", "update_automation_todo_result", "voice_call_ended",
    "voice_call_error", "voice_call_reply", "voice_call_started", "voice_call_wait",
    "voice_turn_end", "workflow_deleted", "workflow_error", "workflow_run_state",
    "workflow_updated",
})

# The value types of a declared field, the /ws grammar. A value type is a string of
# alternatives joined by `|`: `str`, `int` (a number, never a bool), `float` (a number; admits an
# int), `bool`, `list` (a list whose elements have no declared shape), `dict` (an object without
# a declared shape), `null`, a quoted literal (`'running'`, of `[A-Za-z0-9_-]`) for a closed set
# of strings, and `json`, a value passed on as stored, any JSON, only on its own. Canonical form:
# the literals first and sorted, then the names in this tuple's order, `null` last, no duplicate
# and never `int|float`. A nested field's value type is its shape reference instead: the shape's
# name, an object of the shape or null, or the name followed by `[]`, a list of objects of the
# shape; no shape is named after one of these names. In a shape's table one trailing `?` after the
# whole value type (`bool?`, `str|null?`, `history_file[]?`) says that a builder may leave the
# field out; without it every literal that builds the shape holds the key. It is no part of the
# value type: `SHAPE_REQUIRED` below holds what it says and `PAYLOAD_SHAPE_TYPES` drops it. A
# frame's own field takes none, because every one may be absent. scripts/wire_contract.py refuses
# any other form and renders each into TypeScript (`str` string, `int` and `float` number, `bool`
# boolean, `null` null, a literal itself, `list` WireValue[], `dict` and `json` WireValue).
VALUE_TYPE_NAMES: Tuple[str, ...] = ("str", "int", "float", "bool", "list", "dict", "json", "null")

_SHAPE_NAME = re.compile(r"[a-z][a-z_0-9]*")


def _is_reference(token: str) -> bool:
    """Whether a value type is a shape reference (`<shape>` or `<shape>[]`) rather than a value
    type of the grammar: a name of the shape rule that is none of ``VALUE_TYPE_NAMES``."""
    name = token[:-2] if token.endswith("[]") else token
    return _SHAPE_NAME.fullmatch(name) is not None and name not in VALUE_TYPE_NAMES


def _fields(types: Mapping[str, Mapping[str, str]]) -> Mapping[str, frozenset]:
    """The field names of a typed table: owner -> frozenset of its fields."""
    return MappingProxyType({owner: frozenset(fields) for owner, fields in types.items()})


def _plain(declared: Mapping[str, Mapping[str, str]]) -> Mapping[str, Mapping[str, str]]:
    """A declared shape table with the trailing `?` of each field resolved."""
    return MappingProxyType({
        shape: MappingProxyType({field: token.removesuffix("?") for field, token in types.items()})
        for shape, types in declared.items()
    })


def _required(declared: Mapping[str, Mapping[str, str]]) -> Mapping[str, frozenset]:
    """The fields of a declared shape table without a trailing `?`: shape -> its fields."""
    return MappingProxyType({
        shape: frozenset(field for field, token in types.items() if not token.endswith("?"))
        for shape, types in declared.items()
    })


def _nesting(types: Mapping[str, Mapping[str, str]]) -> Mapping[str, Mapping[str, str]]:
    """The nested fields of a typed table: owner -> field -> shape reference, for every owner
    that has one."""
    return MappingProxyType({
        owner: MappingProxyType({field: token for field, token in fields.items()
                                 if _is_reference(token)})
        for owner, fields in types.items()
        if any(_is_reference(token) for token in fields.values())
    })


# The payload fields of the frames the server builds itself that a page rebuilds field by
# field, each with its value type: exactly the keys the server's own producers build, without
# the routing stamp the server writes into some of them itself (`sessionId` of
# `workflow_run_state`, `chat_queued`, `chat_wait`, `document_preview_wait` and
# `history_update`, `roomId` of
# the four room frames), which no set holds (ROUTING_KEYS). A field added here is forwarded by
# its reader (web/app/page.tsx, or web/components/VoiceCallLayer.tsx for `voice_call_wait`) in
# the same change (tests/test_frame_payload_fields.py fails until it is). The four waiting
# places share one projection of `vaf.WaitInfo` (`position`, `eta_ms`, `waited_ms`, built by
# `_wait_place` in web_server.py) and add their own keys after it; `eta_ms` is null until the
# queue can estimate.
SERVER_OWN_PAYLOAD_FIELD_TYPES: Mapping[str, Mapping[str, str]] = MappingProxyType({
    kind: MappingProxyType(types) for kind, types in {
        "maintenance_progress": {"active": "bool", "done": "int", "error": "str", "kind": "str",
                                 "pct": "float", "phase": "str", "total": "int"},
        "workflow_run_state": {"state": "str", "workflowId": "str"},
        "workflow_error": {"code": "str", "error": "str"},
        # The answer to `chat`, on the sending connection: the turn the message became, and the
        # `client_id` the frame carried ("" when it carried none).
        "chat_queued": {"client_id": "str", "turnId": "str"},
        "chat_wait": {"eta_ms": "int|null", "more": "bool", "position": "int",
                      "waited_ms": "int"},
        "stt_wait": {"eta_ms": "int|null", "position": "int", "waited_ms": "int"},
        "voice_call_wait": {"eta_ms": "int|null", "position": "int", "resource": "str",
                            "waited_ms": "int"},
        "document_preview_wait": {"eta_ms": "int|null", "name": "str", "position": "int",
                                  "waited_ms": "int"},
        "history_update": {"autoLoad": "bool", "chatWait": "chat_wait_place",
                           "currentStatus": "str", "isActive": "bool", "live": "bool",
                           "messages": "history_message[]"},
        # The room as a member sees it, the door of an invitee and the Veyllo App room, with the
        # write it answers (`ack`, the write's `client_id`) when it answers one.
        "room_transcript": {"ack": "str", "messages": "room_line[]", "room": "room_view"},
        "room_invite_candidates": {"accounts": "room_invite_account[]", "directory": "bool"},
        "room_invitation": {"invitation": "room_invitation_brief"},
        "room_task_history": {"tasks": "room_task_record[]"},
    }.items()
})
SERVER_OWN_PAYLOAD_FIELDS: Mapping[str, frozenset] = _fields(SERVER_OWN_PAYLOAD_FIELD_TYPES)

# The fields of a nested object of the server's own frames, by shape name, each with its value
# type; the live views' objects are declared beside their fields (`VAF_LIVE_VIEW_SHAPE_TYPES`,
# vaf/core/progress.py), and `PAYLOAD_SHAPE_TYPES` below is the union of the two. A shape is
# an object whose keys are at most these. A shape name follows the type names' rule
# (`[a-z][a-z_0-9]*`), a field the fields' rule. A nested field holds a shape reference (its
# value type, above), and a field some builder of its shape leaves out ends in `?`. Passed on as
# their source holds them, uncoerced: a transcript element's
# `content`, `timestamp`, `kind`, `toolName`, `toolId` and `toolStatus` and an image's `name`
# (the stored message and its metadata), the room's `createdAt` (its manifest), a member's
# `label` (its own file) and a Veyllo App line's `seconds` (the stored task result); each is
# text (a number for `createdAt` and `seconds`) wherever VAF writes it, and only a file edited
# by hand holds anything else: `Message.to_dict` never writes a null, a missing `timestamp` is
# read back as the time of reading, and a missing tool name, tool id or kind leaves the key out
# of the element. As `json`, the values a room passes on as its store or its folds hold them
# (the module docstring names them).
SERVER_OWN_SHAPE_TYPES: Mapping[str, Mapping[str, str]] = MappingProxyType({
    shape: MappingProxyType(types) for shape, types in {
        # The place of a chat's first queued turn as a reload or a chat switch shows it: no
        # `waited_ms`, and `more` beyond the counted places (`_session_chat_wait`).
        "chat_wait_place": {"eta_ms": "int|null", "more": "bool", "position": "int"},
        # One element of a chat's transcript (`_history_projection` in web_server.py): a stored
        # message (`_stored_entry`), a round of a turn stored per round (`_round_entry`) or a
        # message the store does not hold yet (`_prompt_entry`). `files` is attached to an
        # answer afterwards (`_attach_created_files`), and the live record stamps a prompt's
        # `turnId` (`LiveViewLedger.set_prompt`).
        "history_message": {"content": "str", "files": "history_file[]?",
                            "images": "history_image[]?", "kind": "str?", "role": "str",
                            "round": "int?", "roundAnswer": "bool?", "timestamp": "str",
                            "toolId": "str?", "toolName": "str?", "toolStatus": "str?",
                            "turnId": "str?"},
        # A user message's image as the chat shows it (`_projected_image`).
        "history_image": {"name": "str", "url": "str"},
        # A file the chat announced, as the chip on its answer (`_file_chip`).
        "history_file": {"name": "str", "path": "str", "purpose": "str?", "toolId": "str?"},
        # The room object of `room_transcript`: the member view (`_send_room_transcript`), the
        # door (`_room_door_payload`, with `invited`) and the Veyllo App room (`view` in
        # vaf/core/app_link/room.py, with `appRoom`). `roomId` is the room's own id, data and no
        # stamp (ROUTING_KEYS). `role` is null in the view that answers the closing of a room,
        # which has left the viewer's room rows; `me` only when, in addition, the viewer's handle
        # cannot be derived.
        "room_view": {"agentMode": "str?", "agentPeer": "str?", "agentWorkers": "room_worker[]?",
                      "appRoom": "app_room_state?", "canInvite": "bool", "canManage": "bool",
                      "closed": "bool", "createdAt": "float?", "id": "str",
                      "invitations": "room_invitation_entry[]?", "invited": "room_invited?",
                      "me": "str|null", "members": "int", "members_list": "room_member[]",
                      "mission": "str?", "readPositions": "room_read_position[]?",
                      "role": "str|null?", "roomId": "str", "roomKind": "str", "shared": "bool?",
                      "tasks": "room_task[]?", "title": "str", "topic": "str?",
                      "typing": "room_typing[]?", "votes": "room_vote[]?"},
        # One member, as the three room views list them; the door and the Veyllo App room only
        # name, label and role (and the app room the kind).
        "room_member": {"can": "json?", "card": "json?", "kind": "str?", "label": "str",
                        "lease": "float?", "partner": "str?", "partnerLabel": "str?",
                        "peer": "str", "protected": "bool?", "role": "str", "stale": "bool?"},
        # The invitation an invitee's door shows (`_room_door_payload`).
        "room_invited": {"by": "str", "expiresAt": "float", "invitationId": "str"},
        # Who is composing (`derive_room_presence`, and the Veyllo App room's turn).
        "room_typing": {"kind": "str", "label": "str", "peer": "str"},
        # A read receipt (`derive_room_presence`).
        "room_read_position": {"label": "str", "peer": "str", "readAt": "float",
                               "readTo": "int"},
        # One worker card of the viewer's agent (`_worker_card_entry`); `done` and `total` are
        # null until the worker counts its steps.
        "room_worker": {"done": "int|null", "started": "str", "status": "str", "task": "str",
                        "total": "int|null", "type": "str"},
        # One task of the live board (the member view).
        "room_task": {"assignee": "str", "id": "str", "progress": "json", "quiet": "bool",
                      "reports": "int", "requester": "str", "result": "str",
                      "silentFor": "float", "status": "str", "title": "str", "ts": "float"},
        # One open vote (the member view), with its ballots.
        "room_vote": {"askedBy": "str", "ballots": "room_ballot[]", "closed": "bool",
                      "deadline": "float", "everyoneVoted": "bool", "id": "str", "mine": "str",
                      "options": "json", "question": "str", "tally": "json", "voted": "int",
                      "waitingFor": "json"},
        "room_ballot": {"choice": "str", "label": "str"},
        # One invitation the room handed out (`_room_invitations`); `decidedAt` is null until
        # it is decided.
        "room_invitation_entry": {"acceptedAs": "str", "decidedAt": "float|null",
                                  "display": "str", "expiresAt": "float", "id": "str",
                                  "invitedBy": "str", "kind": "str", "mintedAt": "float",
                                  "status": "str"},
        # The Veyllo App room's state (`view` in vaf/core/app_link/room.py).
        "app_room_state": {"agentName": "str", "canWrite": "bool", "connected": "bool",
                           "devices": "int", "handle": "str", "reason": "str",
                           "sessions": "json"},
        # One line of a room: an agent room's line (the member view) or a line of the Veyllo App
        # room (`_line` in vaf/core/app_link/room.py, `resent` written by its `_build`).
        "room_line": {"code": "str?", "device": "str?", "files": "json?", "id": "str",
                      "kind": "str", "label": "str", "lamport": "int?", "msg": "str?",
                      "peer": "str", "pending": "bool?", "reason": "str?", "reply_to": "str?",
                      "resend_of": "str?", "resent": "bool?", "role": "str", "seconds": "int?",
                      "state": "str?", "text": "str", "to": "json", "toLabel": "str?",
                      "ts": "float", "verdict": "str?"},
        # One account a member could invite (`_room_invite_candidates`).
        "room_invite_account": {"expiresAt": "float", "online": "bool", "state": "str",
                                "username": "str"},
        # The briefing of one agent invitation (the `room_invitation` frame).
        "room_invitation_brief": {"briefing": "str", "display": "str", "expiresAt": "float",
                                  "id": "str", "role": "str"},
        # One task of a room's whole record (the `room_task_history` frame).
        "room_task_record": {"assignee": "str", "id": "str", "reports": "int",
                             "requester": "str", "result": "str", "started": "float",
                             "status": "str", "title": "str", "ts": "float"},
    }.items()
})

# Every declared shape, the framework's and the server's own (the two key sets are disjoint), as
# declared: a field's value type with its `?`, if it has one.
_DECLARED_SHAPE_TYPES: Mapping[str, Mapping[str, str]] = {
    **VAF_LIVE_VIEW_SHAPE_TYPES, **SERVER_OWN_SHAPE_TYPES,
}
# The same shapes with every field's plain value type. The `?` is resolved here, once, so no
# reader of a value type meets it; one `?` only, so a second one stays and is refused.
PAYLOAD_SHAPE_TYPES: Mapping[str, Mapping[str, str]] = _plain(_DECLARED_SHAPE_TYPES)
# The fields every object of a shape carries: shape -> its fields without the `?`.
SHAPE_REQUIRED: Mapping[str, frozenset] = _required(_DECLARED_SHAPE_TYPES)
PAYLOAD_SHAPES: Mapping[str, frozenset] = _fields(PAYLOAD_SHAPE_TYPES)

# The frames of PAYLOAD_FIELDS (below) with each field's value type, each value its declaration's
# own map. Generated into web/lib/wsProtocol.ts (`PayloadValueTypes`, its plain fields; a nested
# field is typed by its shape) and recorded in the snapshot's `payload_value_types`, so a removed
# or changed value type is a break.
PAYLOAD_FIELD_TYPES: Mapping[str, Mapping[str, str]] = MappingProxyType({
    **VAF_LIVE_VIEW_FIELD_TYPES, **VAF_EVENT_FIELD_TYPES, **SERVER_OWN_PAYLOAD_FIELD_TYPES,
})

# The nested fields of a declared frame: type -> field -> shape reference, derived from the
# typed tables of all three sources (a field whose value type is a shape reference). The field is
# one of the type's declared fields (PAYLOAD_FIELDS), the reference names one of PAYLOAD_SHAPES.
PAYLOAD_NESTED: Mapping[str, Mapping[str, str]] = _nesting(PAYLOAD_FIELD_TYPES)

# The nested fields of a declared shape: shape -> field -> shape reference, read like
# PAYLOAD_NESTED. The field is one of the shape's fields (PAYLOAD_SHAPES).
SHAPE_NESTED: Mapping[str, Mapping[str, str]] = _nesting(PAYLOAD_SHAPE_TYPES)

# The other frames a chat page handles, with each field's value type; the module docstring says
# why they are a table of their own. Every key a builder of the frame writes is here, without the
# routing stamp. `decision` is `vaf.core.trust.Decision`; `aborted` is `tool_dispatch.abort_kind`.
CHAT_FRAME_FIELD_TYPES: Mapping[str, Mapping[str, str]] = MappingProxyType({
    kind: MappingProxyType(types) for kind, types in {
        "auth_state": {"accountId": "str|null", "authenticated": "bool", "chatFields": "list",
                       "protocolVersion": "int", "role": "str|null", "username": "str|null"},
        "session_list": {"sessions": "session_row[]"},
        # Each event as it was sent live, so its fields are those of its own type.
        "live_replay": {"events": "list"},
        "agent_message_update": {"answer": "bool", "content": "str", "role": "str",
                                 "round": "int", "turnId": "str|null"},
        "agent_message_append": {"content": "str", "kind": "str", "role": "str",
                                 "turnId": "str|null"},
        "clear_last_assistant": {"round": "int"},
        "tool_update": {"aborted": "'stopped'|'timeout'", "data": "str|null", "name": "str",
                        "subType": "'end'|'error'|'start'", "timestamp": "str", "toolId": "str",
                        "turnId": "str|null"},
        "message_complete": {"content": "str", "turnId": "str|null"},
        "generation_stopped": {"subagentsKept": "bool"},
        "gate_decision": {"decision": "'allow_always'|'allow_chat'|'allow_once'|'cancel'",
                          "gate_id": "str", "tool": "str"},
        "gate_expired": {"gate_id": "str"},
        "session_unread": {},
        "file_created": {"filePath": "str", "purpose": "str", "title": "str",
                         "toolId": "str|null", "turnId": "str|null"},
        "error": {"client_id": "str", "code": "str", "command": "str", "message": "str"},
    }.items()
})

# A row of `session_list` (`session_list_payload` in vaf/core/session.py): the six keys every row
# has, and what a room's or the Veyllo App room's row adds. Written like the shapes above, with
# the trailing `?`.
_DECLARED_CHAT_SHAPES: Mapping[str, Mapping[str, str]] = {
    "session_row": {"appRoom": "dict?", "closed": "bool?", "date": "str",
                    "expiresAt": "float?", "id": "str", "invitationId": "str?",
                    "invited": "bool?", "invitedBy": "str?",
                    "kind": "'app_room'|'chat'|'room'", "members": "int?",
                    "messageCount": "int", "role": "str?", "roomId": "str?",
                    "roomKind": "str?", "source": "str|null", "title": "str",
                    "unread": "int?"},
}
CHAT_SHAPE_TYPES: Mapping[str, Mapping[str, str]] = _plain(_DECLARED_CHAT_SHAPES)
CHAT_SHAPE_REQUIRED: Mapping[str, frozenset] = _required(_DECLARED_CHAT_SHAPES)

# The frames a chat page sends: every key the handler reads of each (`cmd.get` in the branch, and
# `_chat_fields` for `chat`), with the value it takes. `scope` stops the chat's sub-agents too
# when it is `all`.
CLIENT_FIELD_TYPES: Mapping[str, Mapping[str, str]] = MappingProxyType({
    kind: MappingProxyType(types) for kind, types in {
        "get_sessions": {},
        "new_session": {},
        "load_session": {"id": "str"},
        "chat": {"atFiles": "list", "client_id": "str", "codeViewerFile": "dict",
                 "content": "str", "editorDocument": "dict", "editorSelections": "list",
                 "files": "list", "imageViewerContext": "dict", "markedRegion": "dict",
                 "sessionId": "str", "sidebarDocuments": "list", "subAgentWindow": "str",
                 "subAgentWindowDetail": "str", "workFolder": "str"},
        "stop_generation": {"scope": "'all'", "sessionId": "str"},
        "gate_response": {"decision": "'allow_always'|'allow_chat'|'allow_once'|'cancel'",
                          "gate_id": "str", "sessionId": "str"},
    }.items()
})

# The routing stamps the web interface and the server write into a frame beside its payload:
# the chat (`sessionId`) and the room (`roomId`) it belongs to. Any frame may carry them, and
# no declared payload field set or shape holds one (tests/test_frame_payload_fields.py),
# except `room_view.roomId`, the room object's own id, which is data and no stamp. The
# per-type stamps of docs/EMBEDDING.md (`turnId`, `timestamp`) sit on types whose fields are
# not declared; `turnId` of `turn_left_queue` and `chat_queued` is their payload.
# Generated into web/lib/wsProtocol.ts (ROUTING_KEYS, an optional key of every
# frame type) and recorded in the snapshot's `routing_keys`.
ROUTING_KEYS = frozenset({"roomId", "sessionId"})

SERVER_TYPES = PORT_FRAME_TYPES | SERVER_OWN_TYPES

# The speakers of a `new_log` line the web UI shows in the chat's live step line: a line is a
# step line when its source contains one of these words (so `Step 2/3`, `Router Debug`,
# `Document Agent` and `Sub-Agent` are step lines too). Every other speaker - the CLI
# commands' `Error`, `Warning` and `Success`, `Debug`, `Context` and the like - is terminal
# narration the step list leaves out on purpose. A speaker a direct `narrate(...)` call names
# must contain one of them (tests/test_narration_port.py). Generated into web/lib/wsProtocol.ts
# in this order; a word is ASCII letters, digits, spaces, `/` and `-`.
STEP_LIST_SOURCE_WORDS: Tuple[str, ...] = (
    "Agent", "Info", "Router", "Step", "System", "Whare Wananga",
)

# The payload fields of the frames a page rebuilds field by field: the framework's live views
# and events and the server's own frames, each value its declaration's own set (the three key
# sets are disjoint). Generated into web/lib/wsProtocol.ts (`PAYLOAD_FIELDS`, `DeclaredView`,
# and the frame types `PayloadFrame` and `ServerFrame`) and recorded in the snapshot's
# `payload_fields`.
PAYLOAD_FIELDS: Mapping[str, frozenset] = MappingProxyType({
    **VAF_LIVE_VIEW_FIELDS, **VAF_EVENT_FIELDS, **SERVER_OWN_PAYLOAD_FIELDS,
})

# The HTTP routes a web interface of one's own is written against (the docstring has the rule).
# The step token of a sign-in travels to `setup-2fa` in the `Authorization` header, so it is no
# field there. `GET /api/file` answers the file itself. Not listed because the page does not name
# them: fields only VAF's own interface sends or reads (`remember_me`, `agent_name`).
HTTP_ROUTES: Mapping[str, Mapping[str, Any]] = MappingProxyType({
    route: MappingProxyType({"sends": MappingProxyType(sends), "answers": MappingProxyType(answers),
                             "codes": codes})
    for route, (sends, answers, codes) in {
        "GET /api/auth/me": ({}, {"id": "str", "username": "str", "role": "str"}, ()),
        "POST /api/auth/logout": ({}, {}, ()),
        "POST /api/auth/login": (
            {"username": "str", "password": "str"},
            {"user": "dict?", "requires_2fa": "bool?", "needs_2fa_setup": "bool?",
             "temp_token": "str?"}, ("keys_unavailable", "password_change_required", "sign_in_expired")),
        "POST /api/auth/setup-2fa": ({}, {"qr_code_base64": "str", "secret": "str"},
                                     ("keys_unavailable",)),
        "POST /api/auth/verify-2fa": (
            {"code": "str", "temp_token": "str", "backup_codes": "bool?"},
            {"ok": "bool", "backup_codes": "list?", "temp_token": "str?"},
            ("backup_code_spent", "code_spent", "keys_unavailable", "password_change_required",
             "sign_in_expired")),
        "POST /api/auth/choose-password": (
            {"temp_token": "str", "new_password": "str", "backup_codes": "bool?"},
            {"ok": "bool", "backup_codes": "list?"},
            ("keys_unavailable", "password_common", "password_too_short", "same_password",
             "sign_in_expired")),
        "GET /api/auth/needs-setup": (
            {}, {"needs_setup": "bool", "setup_code_required": "bool?", "protocolVersion": "int"},
            ()),
        "POST /api/auth/bootstrap": (
            {"username": "str", "password": "str", "setup_code": "str?"},
            {"temp_token": "str", "user": "dict"}, ()),
        "GET /api/file": ({"path": "str"}, {}, ()),
        "GET /api/version": ({}, {"version": "str", "protocolVersion": "int"}, ()),
    }.items()
})

# The `code` of an error frame and of an answer frame with an `error` text, and what it means.
# A client decides by the code.
ERROR_CODES: Dict[str, str] = {
    "access_denied": "the connection's account may not act on that chat, room or setting",
    "room_rate": "too many room lines, reactions and ballots in a minute; `client_id` names "
                 "the refused write",
    "room_failed": "a room command failed on the server; the server logged why",
    "room_files_left": "the room is deleted all the same; its shared folder, or part of it, "
                       "stays",
    "room_refused": "the room refused the action; the message is the room's own reason",
    "app_not_paired": "no Veyllo App is paired with this account",
    "invitation_closed": "the invitation is not open (any more)",
    "unknown_account": "an invitation names no VAF account",
    "own_account": "an invitation names the inviting account itself",
    "unknown_type": "the frame's type is missing, not text, or not one this server knows",
    "bad_frame": "the frame is not a JSON object",
    "admin_required": "the action needs an administrator account",
    "invalid_command": "a field the command needs is missing or empty, or holds a value the "
                       "command does not take",
    "not_found": "what the command names does not exist, or no longer (expired included)",
    "conflict": "the command collides with the current state (exists already, decided "
                "already, too close to another automation)",
    "busy": "the resource is busy; the same command may succeed later",
    "old_copy_left": "an old copy of the notes or to-dos could not be removed and would undo "
                     "the change; nothing was changed, the server logged the file",
    "unavailable": "the feature is off or not installed on this server, or no provider answered",
    "blocked": "a security scan blocked it; `can_override` says whether an override is offered",
    "failed": "the server tried and failed; the text says why",
}

# The fixed sentences of the gate's two answers. The received type is not echoed: the client
# holds what it sent, and an echo would hand back whatever text the frame carried.
COMMAND_REFUSALS: Dict[str, str] = {
    "unknown_type": "This server does not know that message type.",
    "bad_frame": "A message must be a JSON object with a type.",
}


def error_frame(code: str, message: str, *, command: Optional[str] = None,
                **extra: Any) -> Dict[str, Any]:
    """The error frame: ``{"type": "error", "code": code, "message": message, "command":
    command, **extra}``, ``command`` only when given. Refuses a code that is not registered,
    so a typo fails a test instead of reaching a client that decides by the code, and a
    ``command`` that is not a registered client type: a client matches the frame to the
    request it sent by that name, so it must be one a client can send."""
    if code not in ERROR_CODES:
        raise ValueError(f"unregistered /ws error code: {code!r}")
    frame: Dict[str, Any] = {"type": "error", "code": code, "message": message}
    if command is not None:
        if command not in CLIENT_TYPES:
            raise ValueError(f"unregistered /ws client type as command: {command!r}")
        frame["command"] = command
    frame.update(extra)
    return frame


def refusal_frame(code: str) -> Dict[str, Any]:
    """The answer to a frame the gate refused (``read_command``'s code). No ``command``: the
    refused type is not echoed."""
    return error_frame(code, COMMAND_REFUSALS[code])


def read_command(text: str) -> Tuple[Optional[dict], Optional[str]]:
    """One text frame of a browser, classified: ``(cmd, None)`` for a JSON object whose
    ``type`` is a registered client type; ``(None, "bad_frame")`` for text that does not parse
    (any parse failure, nesting too deep and an over-long integer included) or parses to
    something that is not an object; ``(None, "unknown_type")`` for an object whose type is
    missing, not a string, or not registered. Never raises. The cost is the parse the handler
    always paid plus one set lookup: frames are bounded by the socket's size ceiling
    (``WS_MAX_SIZE_BYTES``), and deep nesting stops in the parser's recursion limit."""
    try:
        value = json.loads(text)
    except Exception:
        return None, "bad_frame"
    if not isinstance(value, dict):
        return None, "bad_frame"
    kind = value.get("type")
    # The string check first: a list as type would raise in the set lookup (unhashable).
    if not isinstance(kind, str) or kind not in CLIENT_TYPES:
        return None, "unknown_type"
    return value, None
