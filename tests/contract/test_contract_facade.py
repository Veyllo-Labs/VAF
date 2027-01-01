# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Contract: the `import vaf` surface (docs/EMBEDDING.md, "What is and isn't stable").

Vendored by embedders and run against a pip-installed vaf: every assertion
here is a promise a stranger's code may rely on. Removing, renaming or
retyping one of these names is a breaking change.
"""
import re

import pytest

import vaf


EXPORTED = [
    "AccountEndError",
    "AccountNameRefused",
    "Agent",
    "AgentEvent",
    "AuditFinding",
    "AuditReport",
    "BOOKKEEPING_KINDS",
    "BaseTool",
    "ConfirmationNotice",
    "CoreAgent",
    "DocumentText",
    "EgressPolicy",
    "EgressRefused",
    "EnvironmentManager",
    "NON_CONVERSATION_KINDS",
    "OfficeFileUnreadable",
    "PathEscape",
    "QueueBusy",
    "RECALC_REASON_CODES",
    "RateWindow",
    "ReaderUnavailable",
    "RemoteRefused",
    "RemoteRoom",
    "ResourceQueue",
    "Room",
    "RoomError",
    "RoomTriggerWatch",
    "SOUL_CONTINUITY_ADDENDUM",
    "ScriptedBackend",
    "StoreError",
    "ToolCallHooks",
    "ToolCallOutcome",
    "ToolCaller",
    "ToolRequest",
    "TurnOutcome",
    "TurnRound",
    "TurnStatus",
    "UI_EVENT_TYPES",
    "UnsafeName",
    "UploadVerdict",
    "VoiceTurnEngine",
    "WaitInfo",
    "WorkbookEdit",
    "WorkbookModel",
    "WorkbookOperationError",
    "WorkbookRecalc",
    "WorkbookStream",
    "WriteRefused",
    "__version__",
    "account_allows_tool",
    "add_account_end_step",
    "add_confirmation_listener",
    "add_event_listener",
    "add_revocation_listener",
    "advise_tools",
    "announce_change",
    "announce_document",
    "announce_file",
    "answer_confirmation",
    "begin_account_end",
    "build_capability_addendum",
    "check_account_name",
    "code_audit",
    "contained_path",
    "current_work_folder",
    "delete_kept_data",
    "derive_peer_id",
    "describe_error",
    "describe_room_entry",
    "document_text",
    "edit_workbook",
    "egress_session",
    "ended_accounts",
    "extract_pdf_markdown",
    "fold_room_owners",
    "fold_room_tasks",
    "fold_room_votes",
    "get_current_turn_id",
    "get_environment_manager",
    "inspect_upload",
    "install_thread_excepthook",
    "invited_rooms",
    "is_error_reply",
    "is_host_config",
    "is_overlong_path",
    "is_remote_path",
    "is_vaf_state",
    "jail_allows",
    "joined_rooms",
    "list_sessions",
    "list_standing_grants",
    "mark_trusted_dir",
    "markers",
    "model_text",
    "open_for_write",
    "open_workbook",
    "own_links_as_labels",
    "participant_key",
    "pending_confirmation",
    "project_dir_refusal",
    "queue_metrics",
    "read_workbook",
    "recalculate_workbook",
    "record_threat",
    "remove_confirmation_listener",
    "remove_event_listener",
    "remove_revocation_listener",
    "resource_queue",
    "restore_account",
    "resume_account_ends",
    "returned_turn_copy",
    "revoke_account",
    "revoke_standing_grants",
    "room_invitation",
    "run_project_git",
    "safe_entry_name",
    "session_context",
    "set_account_allowlist_resolver",
    "set_account_directory_resolver",
    "set_confirmation_bypass_resolver",
    "set_current_session_id",
    "set_current_turn_id",
    "set_tool_policy",
    "stop_account_work",
    "stop_session",
    "stored_turn_copy",
    "strip_think_blocks",
    "terminal_text",
    "unread_counts",
    "user_jail",
    "wait_for_confirmation",
    "walk_allowed",
    "work_folder",
    "workbook_text",
]


def test_the_facade_exports_exactly_the_documented_names():
    """Spelled out rather than derived: a new export must be added HERE (and
    get its own contract tests) before it ships, and a dropped one fails."""
    assert sorted(vaf.__all__) == EXPORTED
    assert dir(vaf) == sorted(vaf.__all__)


def test_every_exported_name_resolves_lazily():
    """The facade serves its names via PEP 562; a name in __all__ that
    __getattr__ does not serve would be a broken promise."""
    for name in EXPORTED:
        assert getattr(vaf, name) is not None, f"vaf.{name} did not resolve"


def test_check_account_name_answers_the_name_to_store_or_refuses_with_a_code():
    """What an application with its own accounts relies on: the cleaned name back, or a
    ValueError with `code`, `message` and `params`."""
    accounts = [("alice", "scope-1")]
    assert vaf.check_account_name("  Jose\u0301 ", accounts) == "Jos\u00e9"
    for name, code, params in (("x", "username_invalid", {"min": 2, "max": 50}),
                               ("a/b", "username_characters", {"reason": "sign"}),
                               ("al.ice", "username_taken", {})):
        with pytest.raises(vaf.AccountNameRefused) as refused:
            vaf.check_account_name(name, accounts)
        assert isinstance(refused.value, ValueError)
        assert (refused.value.code, refused.value.params) == (code, params)
        assert refused.value.message and refused.value.message == str(refused.value)


def test_an_unknown_name_raises_attribute_error():
    with pytest.raises(AttributeError):
        vaf.definitely_not_part_of_the_contract  # noqa: B018


def test_version_is_a_pep440_string():
    # The VALUE changes every release; the type and format are the contract.
    assert isinstance(vaf.__version__, str)
    assert re.match(
        r"^\d+(\.\d+)*((a|b|rc)\d+)?(\.post\d+)?(\.dev\d+)?$", vaf.__version__
    ), f"__version__ {vaf.__version__!r} is not PEP 440"


def test_core_agent_is_the_engine_class_itself():
    """Documented: vaf.CoreAgent (a.k.a. vaf.core.agent.Agent) - identity,
    not a wrapper, so the two can never drift."""
    from vaf.core.agent import Agent as EngineAgent  # the documented alias target

    assert vaf.CoreAgent is EngineAgent


def test_the_resolver_setter_is_the_engine_function_itself():
    """Same rule as CoreAgent: the facade re-exports the engine's function,
    it does not wrap it."""
    import vaf.core.tool_dispatch as td  # re-export source named in EMBEDDING.md

    assert vaf.set_account_allowlist_resolver is td.set_account_allowlist_resolver
    assert vaf.set_confirmation_bypass_resolver is td.set_confirmation_bypass_resolver
    assert vaf.ToolCallOutcome is td.ToolCallOutcome
    assert vaf.advise_tools is td.advise_tools


def test_the_session_names_are_the_engine_objects_themselves():
    import vaf.core.session as session_mod  # re-export source named in EMBEDDING.md
    import vaf.core.subagent_ipc as ipc  # re-export source named in EMBEDDING.md

    assert vaf.list_sessions is session_mod.list_sessions
    assert vaf.set_current_session_id is ipc.set_current_session_id
    assert vaf.session_context is ipc.session_context
    assert vaf.set_current_turn_id is ipc.set_current_turn_id
    assert vaf.get_current_turn_id is ipc.get_current_turn_id


def test_pdf_extraction_is_the_engine_function_itself():
    import vaf.core.pdf_extract as pe  # re-export source named in EMBEDDING.md

    assert vaf.extract_pdf_markdown is pe.extract_pdf_markdown


def test_the_document_names_are_the_engine_objects_themselves():
    import vaf.core.office_convert as oc  # re-export source named in EMBEDDING.md

    assert vaf.document_text is oc.document_text
    assert vaf.DocumentText is oc.DocumentText


def test_the_workbook_names_are_the_engine_objects_themselves():
    import vaf.core.office_package as op  # re-export source named in EMBEDDING.md
    import vaf.core.workbook_model as wm  # re-export source named in EMBEDDING.md

    assert vaf.open_workbook is op.open_workbook
    assert vaf.OfficeFileUnreadable is op.OfficeFileUnreadable
    assert vaf.read_workbook is wm.read_workbook
    assert vaf.WorkbookModel is wm.WorkbookModel
    assert vaf.workbook_text is wm.workbook_text
    import vaf.core.workbook_edit as we  # re-export source named in EMBEDDING.md
    assert vaf.edit_workbook is we.edit_workbook
    assert vaf.WorkbookEdit is we.WorkbookEdit
    assert vaf.WorkbookOperationError is we.WorkbookOperationError
    assert issubclass(vaf.WorkbookOperationError, ValueError)
    import vaf.core.workbook_pool as wp  # re-export source named in EMBEDDING.md
    assert vaf.WorkbookStream is wp.WorkbookStream
    import vaf.core.workbook_recalc as wr  # re-export source named in EMBEDDING.md
    assert vaf.recalculate_workbook is wr.recalculate_workbook
    assert vaf.WorkbookRecalc is wr.WorkbookRecalc
    assert vaf.ReaderUnavailable is wp.ReaderUnavailable
    assert issubclass(vaf.ReaderUnavailable, RuntimeError)


def test_the_tool_contract_names_are_classes_with_their_documented_members():
    assert isinstance(vaf.BaseTool.identity_kwargs, tuple)
    assert callable(vaf.BaseTool.log)
    assert callable(vaf.ToolCaller.execute)
    assert callable(vaf.ToolCaller.call)
    assert {f for f in vaf.ToolCallOutcome.__dataclass_fields__} == {
        "result", "dispatched", "advised_tools"}
    for method in ("deny", "ask", "allow"):
        assert callable(getattr(vaf.ToolRequest, method)), f"ToolRequest lost {method}()"
    assert callable(vaf.user_jail)


# ── rooms ──────────────────────────────────────────────────────────────────

def test_a_room_can_be_opened_read_and_closed_through_the_facade_alone(tmp_path):
    """The contract an embedder actually depends on: a whole room, start to finish,
    without importing anything private.

    `base` keeps this off the real store. Everything else is the shipped path.
    """
    room = vaf.Room.create(kind="round", owner_scope="tenant-a", base=tmp_path,
                           topic="Contract")
    key = vaf.participant_key("agent", "tenant-a")
    me = room.join(display="App", scope_id="tenant-a",
                   peer_id=vaf.derive_peer_id(key, room.room_id))
    room.say(me, "hello")

    lines = [vaf.describe_room_entry(e) for e in room.transcript()]
    assert lines[-1] == "hello"

    room.close(me, reason="done")
    with pytest.raises(vaf.RoomError):
        room.say(me, "and again")


def test_the_room_says_whose_words_woke_a_turn(tmp_path):
    """The question an embedder asks before it lets a room-driven run read its user's data
    (docs/EMBEDDING.md, Rooms and `RoomTriggerWatch`): the user's own handle derives from
    the account's `cli` lane, and a mix is never the user's words alone."""
    room = vaf.Room.create(kind="round", owner_scope="tenant-a", base=tmp_path)
    user = vaf.derive_peer_id(vaf.participant_key("cli", "tenant-a"), room.room_id)

    assert room.wake_authority("tenant-a", [user]) == {
        "from_user": True, "from_user_only": True, "from_authority": True}
    mixed = room.wake_authority("tenant-a", [user, "p-guest"])
    assert mixed["from_user"] is True and mixed["from_user_only"] is False
    assert room.wake_authority("tenant-a", []) == {
        "from_user": False, "from_user_only": False, "from_authority": False}


def test_the_lookup_and_the_handle_derivation_work_together(tmp_path):
    """MUTATION: drop derive_peer_id from the facade.

    Without it `participant_key` and `joined_rooms` cannot be used together at all: a
    room joined with a minted handle is invisible to the lookup, so two exported names
    would be useless without a third that was not exported. Found by writing the
    example rather than by counting call sites.
    """
    import vaf.core.a2a.store as store_mod

    original = store_mod.rooms_root
    store_mod.rooms_root = lambda base=None: tmp_path if base is None else __import__(
        "pathlib").Path(base)
    try:
        room = vaf.Room.create(kind="round", owner_scope="tenant-b", base=tmp_path)
        key = vaf.participant_key("agent", "tenant-b")
        room.join(display="App", scope_id="tenant-b",
                  peer_id=vaf.derive_peer_id(key, room.room_id))

        found = [r.room_id for r, _identity in vaf.joined_rooms(key)]
        assert room.room_id in found
    finally:
        store_mod.rooms_root = original


def test_the_room_errors_are_distinguishable(tmp_path):
    """An embedder branches on these: the room said no, the room is not there, or the
    id was never a valid one."""
    assert issubclass(vaf.RoomError, Exception)
    with pytest.raises(vaf.StoreError):
        vaf.Room.open("no-such-room-here", base=tmp_path)
    with pytest.raises(vaf.UnsafeName):
        vaf.Room.open("../escape", base=tmp_path)


def test_an_invitation_carries_the_briefing(tmp_path):
    room = vaf.Room.create(kind="chain", owner_scope="tenant-a", base=tmp_path)
    key = vaf.participant_key("agent", "tenant-a")
    me = room.join(display="App", scope_id="tenant-a",
                   peer_id=vaf.derive_peer_id(key, room.room_id))

    row = vaf.room_invitation(room, me, display="Guest")
    assert row["ticket"] and row["role"] == "worker"
    assert row["ticket"] in row["briefing"]
