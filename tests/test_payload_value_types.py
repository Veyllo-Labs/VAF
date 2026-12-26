# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The value types of the declared /ws fields: one typed source, read against the producers.

Every declared field of a frame or a shape has its value type where its name is declared: the
framework's live views (`VAF_LIVE_VIEW_FIELD_TYPES`, vaf/core/progress.py) with the objects
inside them (`VAF_LIVE_VIEW_SHAPE_TYPES`, there too) and events (`VAF_EVENT_FIELD_TYPES`,
vaf/core/agent_events.py), the server's own frames (`SERVER_OWN_PAYLOAD_FIELD_TYPES`) and their
shapes (`SERVER_OWN_SHAPE_TYPES`, both in vaf/harness/ws_protocol.py). The name sets and the
nestings are derived from them. This module pins the tables against the grammar
(`VALUE_TYPE_NAMES`), against the typed copy the sub-agent bridge holds (`SubAgentStreamUpdate`,
`WorkflowUpdate`), against what the pure builders really return, against the two closed sets of
literals and their producers, and against the producers' own expressions where those say their
type. The byte tests of the declared frames read every
frame they capture against the same tables (tests/_value_types.py).
"""
import ast
import subprocess
import typing
from pathlib import Path
from types import MappingProxyType, SimpleNamespace, UnionType

import pytest

from _page_frames import _own_returns, _parents, frame_producer_values, name_bindings
from _page_frames import _tree_of as _scanned_tree
from _value_types import admits, assert_conforms, conformance_problems
from test_frame_payload_fields import _DECLARED as _OTHER_LITERAL
from test_frame_payload_fields import (_NESTED, _NOT_PRODUCERS, _SCAN, _SHAPE_NESTED, _SHAPES,
                                       _VIEW_ANCHORS)
from test_live_view_wire_types import _DECLARED as _VIEW_LITERAL
from test_live_view_wire_types import (_VIEW_NESTED, _VIEW_SHAPE_NESTED, _VIEW_SHAPES,
                                       _assigned_dict, _function, _publish_firsts,
                                       _publisher_of, _tree_of, view_element_literals)
from vaf.core.agent_events import VAF_EVENT_FIELD_TYPES, VAF_EVENT_FIELDS
from vaf.core.progress import VAF_LIVE_VIEW_FIELD_TYPES, VAF_LIVE_VIEW_FIELDS
from vaf.harness import ws_protocol
from vaf.harness.ws_protocol import (PAYLOAD_FIELD_TYPES, PAYLOAD_FIELDS, PAYLOAD_NESTED,
                                     PAYLOAD_SHAPE_TYPES, PAYLOAD_SHAPES, SHAPE_NESTED,
                                     VALUE_TYPE_NAMES)

ROOT = Path(__file__).resolve().parents[1]
DECLARING = ("vaf/core/progress.py", "vaf/core/agent_events.py", "vaf/harness/ws_protocol.py")


def _wire():
    import importlib.util
    spec = importlib.util.spec_from_file_location("wire_contract_types",
                                                  ROOT / "scripts" / "wire_contract.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _reference(token: str):
    name = token[:-2] if token.endswith("[]") else token
    return name if name in PAYLOAD_SHAPE_TYPES else None


# ── T1: one canonical value type per declared field ─────────────────────────────────────────

def test_every_declared_field_has_one_value_type() -> None:
    """Every field of every declared frame and shape has exactly one value type: a nested field
    its shape reference (the literal nestings of tests/test_live_view_wire_types.py and
    tests/test_frame_payload_fields.py), every plain field a token of the grammar in its
    canonical form. The name sets and nestings are derived from the typed tables, the tables are
    read-only, a frame's types are its source's own map, and no shape is named like a grammar
    name. MUTATIONS: delete a token from progress.py - red (and the literal field pins); write
    `int|float` - red; write `"Str"` - red; give `chatWait` the token `dict` - red; name a shape
    `list` - red."""
    wire = _wire()
    assert tuple(wire.VALUE_TYPE_TS) == VALUE_TYPE_NAMES
    tables = {"frame": PAYLOAD_FIELD_TYPES, "shape": PAYLOAD_SHAPE_TYPES}
    # The field lists the guards pin as literals: a token deleted from a table deletes its field.
    names = {"frame": {**_VIEW_LITERAL, **_OTHER_LITERAL}, "shape": {**_VIEW_SHAPES, **_SHAPES}}
    nests = {"frame": (PAYLOAD_NESTED, {**_VIEW_NESTED, **_NESTED}),
             "shape": (SHAPE_NESTED, {**_VIEW_SHAPE_NESTED, **_SHAPE_NESTED})}
    for what, table in tables.items():
        assert isinstance(table, MappingProxyType)
        assert set(table) == set(names[what]), what
        derived, literal = nests[what]
        assert {k: dict(v) for k, v in derived.items()} == literal, f"{what} nestings"
        for owner, types in table.items():
            assert isinstance(types, MappingProxyType), f"{owner}'s value types are writable"
            assert set(types) == set(names[what][owner]), owner
            for field, token in types.items():
                if field in literal.get(owner, {}):
                    assert token == literal[owner][field], (
                        f"{owner}.{field} is a nested field: its value type is its shape "
                        f"reference {literal[owner][field]!r}, not {token!r}")
                    continue
                assert _reference(token) is None, (
                    f"{owner}.{field}: {token!r} names a shape, but the field is no nesting")
                # Refuses an unknown or non-canonical token with its reason.
                wire.value_type_ts(owner, field, token)
    for shape in PAYLOAD_SHAPE_TYPES:
        assert shape not in VALUE_TYPE_NAMES, f"a shape named {shape!r}, a grammar name"
    sources = (VAF_LIVE_VIEW_FIELD_TYPES, VAF_EVENT_FIELD_TYPES,
               ws_protocol.SERVER_OWN_PAYLOAD_FIELD_TYPES)
    for source in sources:
        for kind, types in source.items():
            assert PAYLOAD_FIELD_TYPES[kind] is types, f"PAYLOAD_FIELD_TYPES[{kind!r}] is a copy"
    assert dict(PAYLOAD_FIELDS) == {k: frozenset(v) for k, v in PAYLOAD_FIELD_TYPES.items()}
    for typed, plain in ((VAF_LIVE_VIEW_FIELD_TYPES, VAF_LIVE_VIEW_FIELDS),
                         (VAF_EVENT_FIELD_TYPES, VAF_EVENT_FIELDS),
                         (ws_protocol.SERVER_OWN_PAYLOAD_FIELD_TYPES,
                          ws_protocol.SERVER_OWN_PAYLOAD_FIELDS),
                         (PAYLOAD_SHAPE_TYPES, PAYLOAD_SHAPES)):
        assert {k: frozenset(v) for k, v in typed.items()} == dict(plain)


def test_no_field_name_is_written_twice() -> None:
    """The name sets are derived from the typed tables: no set literal in the declaring modules
    lists two or more fields of one declared owner and nothing else. MUTATION: write
    `VAF_EVENT_FIELDS` back as a literal of frozensets - red."""
    owners = [set(fields) for fields in {**PAYLOAD_FIELDS, **PAYLOAD_SHAPES}.values()]
    copies = []
    for rel in DECLARING:
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Set):
                continue
            names = {e.value for e in node.elts if isinstance(e, ast.Constant)}
            if len(names) >= 2 and len(names) == len(node.elts) and any(
                    names <= fields for fields in owners):
                copies.append(f"{rel}:{node.lineno}: {sorted(names)}")
    assert not copies, (f"field names written beside the typed tables: {copies}; derive the set "
                        "from the table's keys")


# ── T3: the bridge's typed copy ─────────────────────────────────────────────────────────────

# The frames that cross the sub-agent bridge: every live view (a child's events relayed to
# /api/subagent/stream) and the Workflow Runtime panel's frames (`vaf workflow run`'s child),
# and the subprocess lane's /api/workflow/update model for the workflow frames.
_BRIDGE_KINDS = {"SubAgentStreamUpdate": set(VAF_LIVE_VIEW_FIELD_TYPES) | {
                     "workflow_start", "workflow_update", "workflow_output_stream",
                     "workflow_done"},
                 "WorkflowUpdate": {"workflow_start", "workflow_update",
                                    "workflow_output_stream", "workflow_done"}}
# What an annotation of the bridge admits of the grammar's alternatives (beside null).
_ADMITTED = {str: {"str", "literal"}, int: {"int"}, float: {"float", "int"}, bool: {"bool"},
             list: {"list"}, dict: {"dict"}}


def _admitted(annotation) -> set:
    """The grammar's alternatives an annotation admits. Only a union (`Optional[X]`, `X | None`)
    is taken apart; `List[str]` is a list, whatever its elements."""
    union = typing.get_origin(annotation) in (typing.Union, UnionType)
    args = [a for a in typing.get_args(annotation) if a is not type(None)] if union else [
        annotation]
    out = set()
    for arg in args:
        out |= _ADMITTED.get(typing.get_origin(arg) or arg, set())
    return out


def _bridge_overlap() -> dict:
    """`(model, kind, field)` -> (token, the annotation's admitted alternatives) for every
    declared field of a bridge kind that the model types."""
    import vaf.harness.web_server as server

    out = {}
    for name, kinds in _BRIDGE_KINDS.items():
        model = getattr(server, name)
        for kind in sorted(kinds):
            for field, token in PAYLOAD_FIELD_TYPES[kind].items():
                info = model.model_fields.get(field)
                if info is not None and field != "type":
                    out[(name, kind, field)] = (token, _admitted(info.annotation))
    return out


def test_the_bridge_models_agree_with_the_value_types() -> None:
    """A declared field the bridge model also types is checked twice, and a value of another
    type there is a ValidationError that swallows the run's bridge stream (vaf/core/progress.py,
    "WHAT LOOKS LIKE A FREE FIELD IS A LOADED GUN"). So every alternative of its value type but
    `null` (which the bridge drops, `exclude_none`) is one the annotation admits; a shape
    reference is a list (`<shape>[]`) or an object there. MUTATIONS:
    declare `workflow_update.progress` as `str` - red; type `SubAgentStreamUpdate.steps` as
    `Optional[str]` - red; type `SubAgentStreamUpdate.status` as `List[str]` - red (a list
    annotation is no text, whatever its elements)."""
    overlap = _bridge_overlap()
    assert ("SubAgentStreamUpdate", "subagent_update", "steps") in overlap, "anchor lost"
    assert ("WorkflowUpdate", "workflow_done", "success") in overlap, "anchor lost"
    off = {}
    for key, (token, admitted) in overlap.items():
        if _reference(token) is not None:
            token = "list" if token.endswith("[]") else "dict"
        parts = {"literal" if p.startswith("'") else p for p in token.split("|")} - {"null"}
        if not parts <= admitted:
            off[key] = (token, sorted(admitted))
    assert not off, (f"declared value types the bridge model refuses: {off}; a value of that "
                     "type would drop the run's whole bridge stream")


# ── T4: the pure builders, run ──────────────────────────────────────────────────────────────

def test_the_maintenance_frame_keeps_its_value_types(monkeypatch) -> None:
    """Both branches of the late joiner's maintenance frame. MUTATION: `"done": "0"` in the
    inactive branch of `maintenance_snapshot_frame` - red."""
    from vaf.core import maintenance_state
    from vaf.harness.web_interface import maintenance_snapshot_frame

    for snap in ({"active": False, "kind": "x", "done": 3, "total": 9, "pct": 33.3,
                  "phase": "p", "error": "e"},
                 {"active": True, "kind": "reindex", "done": 3, "total": 9, "pct": 33.3,
                  "phase": "scan", "error": ""}):
        monkeypatch.setattr(maintenance_state.MAINTENANCE, "snapshot", lambda s=snap: dict(s))
        assert_conforms(maintenance_snapshot_frame())


def test_the_coder_window_builders_keep_their_value_types(tmp_path) -> None:
    """The coder window's git state, diffs, file tree and task rows, on a real repository with a
    commit and a change and a plan of two tasks, one of them running. MUTATIONS: `return {}` from
    `_build_file_tree` - red (no list); `"size": str(size)` there - red."""
    import vaf.tools.coder as coder

    repo = tmp_path / "proj"
    repo.mkdir()
    # No global or system git configuration: a developer's `commit.gpgsign` or `core.hooksPath`
    # must not decide whether the fixture commit works (as in tests/test_coder_enforcement.py).
    import os
    env = {"GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@example.invalid",
           "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@example.invalid",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    full = {**os.environ, **env}
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    for args in (["init", "-q"], ["add", "a.py"], ["commit", "-q", "-m", "one"]):
        subprocess.run(["git", *args], cwd=repo, env=full, check=True, timeout=30,
                       capture_output=True)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, env=full, check=True,
                         timeout=30, capture_output=True, text=True).stdout.strip()
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "b.py").write_text("y = 1\n", encoding="utf-8")

    payload = {"git": coder._build_git_state(str(repo)),
               "diffs": coder._build_file_diffs(str(repo), sha, ["b.py"]),
               "fileTree": coder._build_file_tree(str(repo), ["b.py"], "a.py", set()),
               "tasks": coder._task_rows(SimpleNamespace(current_task_idx=1, todos=[
                   {"task": "Write the page", "status": "completed"},
                   {"task": "Write the test", "status": "in_progress"}]))}
    assert payload["git"]["commits"] and len(payload["fileTree"]) == 2
    assert [row["status"] for row in payload["tasks"]] == ["completed", "running"]
    assert_conforms(payload, "coder_state")
    assert_conforms({"tasks": coder._task_rows(None)}, "coder_state")


class _Stop(Exception):
    pass


@pytest.mark.parametrize("wrote,section,title,document_type", [
    ("Intro", "Intro", "Intro", "Intro"), (7, "7", "7", "7"), (2.5, "2.5", "2.5", "2.5"),
    (None, "Section 1", "Document", "report"), ({"text": "Intro"}, "Section 1", "Document", "report"),
    (["Intro"], "Section 1", "Document", "report"), (True, "Section 1", "Document", "report"),
    (" ", "Section 1", "Document", "report")])
def test_the_document_window_gets_text_for_every_title(wrote, section, title, document_type) -> None:
    """The document window's state from a plan in which the model wrote the same JSON value for
    the section's title, the document's title and its type: the window sets each into HTML as
    text. MUTATIONS: `s.setdefault('title', ...)`, or `plan.setdefault` for the title or the type,
    in `_validate_and_repair_plan` - red."""
    from vaf.tools.document_agent import DocumentAgentTool

    tool = DocumentAgentTool.__new__(DocumentAgentTool)
    plan = tool._validate_and_repair_plan({"sections": [{"title": wrote}], "title": wrote,
                                           "document_type": wrote, "filename": wrote})
    assert isinstance(plan["filename"], str) and plan["filename"]
    assert plan["sections"][0]["description"] == section
    states = []

    def emit(force=False):
        states.append(dict(tool._doc_state))
        if len(states) == 2:
            raise _Stop()

    tool._create_document_plan = lambda task: plan
    tool._emit_doc_state = emit
    with pytest.raises(_Stop):
        tool._generate_document("write notes")
    assert (states[-1]["docType"], states[-1]["title"]) == (document_type, title)
    assert states[-1]["sections"][0]["title"] == section
    for state in states:
        assert_conforms(state, "document_state")


def test_the_document_placeholders_keep_their_value_types(monkeypatch) -> None:
    """A placeholder filled from the chat, one from the person's own data and an open one.
    MUTATION: `value, source = None, "open"` in `_resolve_placeholders` - red."""
    from vaf.tools.document_agent import DocumentAgentTool

    tool = DocumentAgentTool.__new__(DocumentAgentTool)
    tool._doc_state = {"sectionsHtml": ["<p>{{NAME}} {{DATE}}</p>", "<p>{{CITY}} {{NAME}}</p>"]}
    monkeypatch.setattr(tool, "_extract_chat_values", lambda task: {"DATE": "1 May"})
    monkeypatch.setattr(tool, "_memory_identity", lambda: {"NAME": "Alice"})
    rows = tool._resolve_placeholders("write a letter")
    assert {row["name"]: row["source"] for row in rows} == {"NAME": "memory", "DATE": "chat",
                                                            "CITY": "open"}
    assert_conforms({"placeholders": rows}, "document_state")


def test_the_librarian_window_keeps_its_value_types(tmp_path, monkeypatch) -> None:
    """The librarian's window from a real folder: the overview, a search by file type with and
    without an answer, an opened folder with its hits, and the cloud drive of a connected
    account beside the two local ones. MUTATIONS: declare `librarian_search.hits` as `int` - red;
    `"kind": "usb"` on a drive - red."""
    from vaf.core.fs_map import FilesystemMap
    from vaf.tools import cloud_storage, librarian

    folder = tmp_path / "Documents"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.pdf").write_bytes(b"x" * 2048)
    (folder / "b.txt").write_text("b", encoding="utf-8")
    monkeypatch.setattr(cloud_storage, "_get_cloud_accounts",
                        lambda username: [{"provider": "google_drive", "label": "Work"}])
    tool = librarian.LibrarianTool.__new__(librarian.LibrarianTool)
    tool.home = tmp_path
    tool.fs_map = FilesystemMap()
    tool.fs_map.build_map = lambda depth: None
    tool.fs_map.map = {"locations": {"Documents": {
        "path": str(folder), "size_bytes": 2049, "total_files": 2, "folder_count": 1}}}
    tool._browse_path = None

    overview = tool._build_librarian_state("what is on this disk")
    assert overview["entries"] and overview["topFolders"] and overview["activity"]
    assert overview["search"] is None and overview["currentFolder"] is None
    assert [("connected" in drive, drive["kind"]) for drive in overview["drives"]] == [
        (False, "disk"), (False, "home"), (True, "cloud")]
    unanswered = tool._build_librarian_state("find all pdfs")
    assert unanswered["search"] == {"query": "*.pdf", "hits": None}
    answered = tool._build_librarian_state("find all pdfs", result="/home/user/a.pdf\nnothing")
    assert answered["search"]["hits"] == 1
    tool._browse_path = str(folder)
    opened = tool._build_librarian_state("find all pdfs")
    assert len(opened["currentFolder"]["entries"]) == 3 and opened["currentFolder"]["types"]
    assert opened["search"]["hits"] == 1
    for state in (overview, unanswered, answered, opened):
        assert_conforms(state, "librarian_state")


def test_the_browser_dock_state_keeps_its_value_types() -> None:
    """The browser agent's dock state, without a history and with two actions in it. MUTATION:
    `"text": None` for an action in `_build_browser_state` - red."""
    from vaf.tools.browser_agent import BrowserAgentTool

    def step(action, goal):
        return SimpleNamespace(model_output=SimpleNamespace(
            action=[SimpleNamespace(model_dump=lambda exclude_none: action)],
            current_state=SimpleNamespace(next_goal=goal)))

    steps = SimpleNamespace(history=[step({"go_to_url": {"url": "https://e.x"}}, "Open the page"),
                                     step({"click_element": {"index": 3}}, None)],
                            urls=lambda: ["about:blank", "https://e.x"])
    state = BrowserAgentTool._build_browser_state(SimpleNamespace(history=steps), "find",
                                                  "https://e.x", 5)
    assert [action["status"] for action in state["actions"]] == ["done", "active"]
    assert_conforms(state, "browser_state")
    bare = SimpleNamespace()
    assert_conforms(BrowserAgentTool._build_browser_state(bare, "find", "https://e.x", 5),
                    "browser_state")
    assert_conforms(BrowserAgentTool._build_browser_state(bare, "", "", 0), "browser_state")


def test_the_lease_states_keep_their_value_types() -> None:
    """`lease_state` with every keyword as its callers hand them."""
    from vaf.core.browser_interactive import lease_state

    for state in (lease_state("busy", "in_use"),
                  lease_state("stopped", "agent_done", resumable=True),
                  lease_state("active", "", saving=True, stream_path="/s?t=1",
                              viewer_connected=False)):
        assert_conforms(state, "browser_interactive_state")


def test_the_waiting_place_keeps_its_value_types() -> None:
    """`_wait_place` with and without an estimate: `eta_ms` is a number or null, never a bool.
    MUTATIONS: declare `chat_wait.eta_ms` as `int` - red (the null place); `"waited_ms":
    info.waited_s > 0` in `_wait_place` - red."""
    import vaf.harness.web_server as server
    from vaf.core.fair_queue import WaitInfo

    for info in (WaitInfo("chat", 2, None, 0.5), WaitInfo("chat", 0, 1.25, 0.0)):
        for kind in ("chat_wait", "stt_wait", "voice_call_wait", "document_preview_wait"):
            assert_conforms(server._wait_place(info), kind)


@pytest.mark.parametrize("token,value,ok", [
    ("int", 1, True), ("int", True, False), ("int", 1.5, False), ("float", 1, True),
    ("float", 1.5, True), ("float", False, False), ("bool", 0, False), ("str", "", True),
    ("str|null", None, True), ("str", None, False), ("list", (), True), ("list", {}, False),
    ("dict", {}, True), ("json", object(), True), ("'running'|'failed'", "failed", True),
    ("'running'|'failed'", "paused", False), ("null", 0, False),
])
def test_admits_reads_the_grammar(token, value, ok) -> None:
    """A bool is no number, a float admits an int, a literal admits only itself."""
    assert admits(token, value) is ok


def test_the_conformance_walks_the_shapes() -> None:
    """A value off its type inside a nested list is found by its path, and so is an object that
    lacks a key every object of its shape has; an optional key (`images`, `kind`), a frame's own
    missing field and an undeclared frame are nothing to report. MUTATIONS: declare
    `history_message.round` as `str` - red; drop the missing keys from `_walk` - red; check a
    frame's own fields too - red (the empty frame)."""
    good = {"type": "history_update", "sessionId": 7, "messages": [
        {"role": "user", "content": "hi", "timestamp": "t", "round": 2,
         "images": [{"name": "a.png", "url": "/u"}]}], "chatWait": None}
    assert conformance_problems(good) == []
    bad = {"type": "history_update", "messages": [{"role": "user", "round": True,
                                                   "images": [{"url": 3}]}]}
    assert conformance_problems(bad) == [
        "history_update.messages[0]: no content, which every history_message has",
        "history_update.messages[0]: no timestamp, which every history_message has",
        "history_update.messages[0].round: True (bool) is no int",
        "history_update.messages[0].images[0]: no name, which every history_image has",
        "history_update.messages[0].images[0].url: 3 (int) is no str"]
    # One object, not a list: a door's invitation inside the room object.
    door = {"type": "room_transcript", "room": {
        **{key: "x" for key in ("id", "roomId", "title", "roomKind", "me")}, "closed": False,
        "members": 1, "canManage": False, "canInvite": False, "members_list": [],
        "invited": {"by": "Alice", "expiresAt": 1.0}}}
    assert conformance_problems(door) == [
        "room_transcript.room.invited: no invitationId, which every room_invited has"]
    assert conformance_problems({"type": "history_update"}) == []
    with pytest.raises(AssertionError, match="no invitationId, which every room_invited has"):
        assert_conforms(door)
    assert conformance_problems({"type": "no_such_frame", "x": object()}) == []


# ── T5: the two closed sets of literals ─────────────────────────────────────────────────────

def _literals(token: str) -> set:
    return {part[1:-1] for part in token.split("|") if part.startswith("'")}


def _status_values(where: str, rel: str, value: ast.AST, tree: ast.Module) -> set:
    """The values one `status` expression can take: a constant; a `<map>.get(event, <default>)`
    of a dict literal bound in the same function; or a name every binding of which in the same
    function (any form, `name_bindings`) is `<name> = <constant>`. `tree` is the scanner's own
    parse, the one the value node belongs to."""
    # The innermost function holding the expression: a nested def starts after its parent.
    scope = max((node for node in ast.walk(tree)
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and any(sub is value for sub in ast.walk(node))),
                key=lambda node: node.lineno, default=None)
    assert scope is not None, (f"{where}: the status expression lies in no function of the tree "
                               "it was read from")
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return {value.value}
    if (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
            and value.func.attr == "get" and isinstance(value.func.value, ast.Name)
            and len(value.args) == 2 and isinstance(value.args[1], ast.Constant)):
        name = value.func.value.id
        maps = [node.value for node in ast.walk(tree) if isinstance(node, ast.Assign)
                and [ast.unparse(t) for t in node.targets] == [name]
                and isinstance(node.value, ast.Dict)]
        assert len(maps) == 1, f"{where}: {name} is bound {len(maps)} times as a dict literal"
        assert all(isinstance(v, ast.Constant) for v in maps[0].values), where
        return {v.value for v in maps[0].values} | {value.args[1].value}
    if isinstance(value, ast.Name):
        parents = _parents(tree)
        found, other = set(), []
        for node, text in name_bindings(scope, value.id, defs=True):
            assign = parents.get(node)
            if (isinstance(node, ast.Name) and isinstance(assign, ast.Assign)
                    and assign.targets == [node] and isinstance(assign.value, ast.Constant)):
                found.add(assign.value.value)
            else:
                other.append(text)
        assert found and not other, (
            f"{where}: {value.id} is bound to something no constant ({'; '.join(other)}); bind "
            "it only as `<name> = \"<status>\"`")
        return found
    raise AssertionError(f"{where}: a workflow_update status the guard cannot read: "
                         f"{ast.unparse(value)}; send a constant, a dict literal's .get with a "
                         "constant default, or a name bound only to constants")


def test_the_literal_value_types_match_their_producers() -> None:
    """`workflow_update.status` is a closed set of literals (the page passes it into the
    Workflow Runtime panel's step state): the union of what every producer of the frame sends,
    exactly. Read off the producers' own expressions: the two `_STATUS` maps with their `.get`
    default, `vaf workflow run`'s if-chain and the builder's literal. The `kind` of a librarian's
    drive is the other one, by which the window picks the drive's icon: the constants of the three
    drive literals. MUTATIONS: `"kind": "usb"` on a drive in vaf/tools/librarian.py - red; add
    `"pause": "paused"` to one `_STATUS` - red; `status, _detail = "paused", None` in the
    if-chain - red (a binding the guard does not read); read the status from a fresh parse of
    the producer's file - red (the expression lies in no function of that tree)."""
    token = PAYLOAD_FIELD_TYPES["workflow_update"]["status"]
    values = frame_producer_values("workflow_update",
                                   _NOT_PRODUCERS | _VIEW_ANCHORS.get("workflow_update", set()),
                                   **_SCAN)
    sent, sites = set(), set()
    for where, rel, key, value in values:
        if key != "status":
            continue
        sites.add(rel)
        sent |= _status_values(where, rel, value, _scanned_tree(rel)[0])
    assert sites >= {"vaf/tools/workflow_executor.py", "vaf/tools/agent_workflow_builder.py",
                     "vaf/cli/cmd/workflow.py"}, f"anchor lost: {sorted(sites)}"
    assert sent == _literals(token), (
        f"workflow_update.status is declared {token!r}, the producers send {sorted(sent)}; "
        "declare the set they send (vaf/core/agent_events.py) and run scripts/wire_contract.py "
        "--write")
    kinds = [(where, value) for where, shape, node in view_element_literals()
             if shape == "librarian_drive"
             for key, value in zip(node.keys, node.values) if key.value == "kind"]
    assert len(kinds) == 3 and all(isinstance(v, ast.Constant) for _, v in kinds), (
        f"anchor lost: the drives' kinds {[(w, ast.unparse(v)) for w, v in kinds]}")
    drive = PAYLOAD_SHAPE_TYPES["librarian_drive"]["kind"]
    assert {v.value for _, v in kinds} == _literals(drive), (
        f"librarian_drive.kind is declared {drive!r}, the librarian sends "
        f"{sorted(v.value for _, v in kinds)}; declare the set it sends (vaf/core/progress.py)")
    other = [f"{kind}.{field}" for kind, types in {**PAYLOAD_FIELD_TYPES,
                                                   **PAYLOAD_SHAPE_TYPES}.items()
             for field, token in types.items() if "'" in token
             and (kind, field) not in {("workflow_update", "status"),
                                       ("librarian_drive", "kind")}]
    assert not other, (f"literal value types without a guard of their producers: {other}; "
                       "read their producers' values here as for workflow_update.status")


# ── T6: the producers' own expressions ──────────────────────────────────────────────────────

_CALL_TYPES = {"str": "str", "int": "int", "len": "int", "float": "float", "bool": "bool",
               "isinstance": "bool", "list": "list", "sorted": "list", "dict": "dict",
               "_shown_folder": "str"}      # the gate's folder name (vaf/core/tool_dispatch.py)


def static_type(node: ast.AST):
    """The basic value type an expression evidently has (rule 1 of the derivation), or None:
    a constant, `str(...)` or an f-string, `int(...)` or `len(...)`, `float(...)` or `round(x,
    n)`, `bool(...)`, `not`, a comparison or `isinstance`, a list display, comprehension or slice
    of one, a dict display, and `a if c else b` when both arms say."""
    if isinstance(node, ast.Constant):
        return {type(None): "null", bool: "bool", int: "int", float: "float",
                str: "str"}.get(type(node.value))
    if isinstance(node, ast.JoinedStr):
        return "str"
    if isinstance(node, (ast.List, ast.ListComp)):
        return "list"
    if isinstance(node, (ast.Dict, ast.DictComp)):
        return "dict"
    if isinstance(node, ast.Compare) or (isinstance(node, ast.UnaryOp)
                                          and isinstance(node.op, ast.Not)):
        return "bool"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id == "round":
            return "float" if len(node.args) == 2 else "int"
        return _CALL_TYPES.get(node.func.id)
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
        return static_type(node.value)
    if isinstance(node, ast.IfExp):
        body, orelse = static_type(node.body), static_type(node.orelse)
        return f"{body}|{orelse}" if body and orelse else None
    return None


def _token_admits_static(token: str, kind: str, node: ast.AST) -> bool:
    parts = token.split("|")
    if "json" in parts:
        return True
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and any(
            p.startswith("'") for p in parts):
        return "str" in parts or f"'{node.value}'" in parts
    return kind in parts or (kind == "int" and "float" in parts)


# The live views' anchored literals (tests/test_live_view_wire_types.py reads their keys there):
# the value nodes their keys hold.
def _anchored_values() -> list:
    out = []
    for rel, kind, func, target in (
            ("vaf/tools/coder.py", "coder_state", "_emit_coder_state", "payload"),
            ("vaf/tools/research_agent.py", "research_state", "_emit_research_state",
             "payload")):
        node = _assigned_dict(_function(_tree_of(rel), func, rel), target, rel)
        out += [(f"{rel}:{v.lineno}", kind, k.value, v) for k, v in zip(node.keys, node.values)]
    for rel, kind, func in (("vaf/tools/librarian.py", "librarian_state",
                             "_build_librarian_state"),
                            ("vaf/tools/browser_agent.py", "browser_state",
                             "_build_browser_state"),
                            ("vaf/core/browser_interactive.py", "browser_interactive_state",
                             "lease_state")):
        for ret in _own_returns(_function(_tree_of(rel), func, rel)):
            if isinstance(ret.value, ast.Dict):
                out += [(f"{rel}:{v.lineno}", kind, k.value, v)
                        for k, v in zip(ret.value.keys, ret.value.values)
                        if isinstance(k, ast.Constant)]
    # The literals a module's one `StatePublisher("<kind>")` publishes.
    for rel, kind in (("vaf/tools/learn_job.py", "learn_state"),
                      ("vaf/tools/coder.py", "subagent_update")):
        tree = _tree_of(rel)
        for arg in _publish_firsts(tree, _publisher_of(tree, kind, rel)):
            if isinstance(arg, ast.Dict):
                out += [(f"{rel}:{v.lineno}", kind, k.value, v)
                        for k, v in zip(arg.keys, arg.values) if isinstance(k, ast.Constant)]
    rel = "vaf/tools/document_agent.py"
    node = _assigned_dict(_tree_of(rel), "self._doc_state", rel)
    out += [(f"{rel}:{v.lineno}", "document_state", k.value, v)
            for k, v in zip(node.keys, node.values)]
    return out


def _static_sites() -> list:
    # The objects inside the live views first: their literals, by shape.
    out = [(where, shape, key.value, value) for where, shape, node in view_element_literals()
           for key, value in zip(node.keys, node.values)]
    for kind in sorted(PAYLOAD_FIELDS):
        for where, _rel, key, value in frame_producer_values(
                kind, _NOT_PRODUCERS | _VIEW_ANCHORS.get(kind, set()), **_SCAN):
            out.append((where, kind, key, value))
    return out + _anchored_values()


# Measured on the tree this was written on: the (type, field) pairs with at least one producer
# expression whose type rule 1 reads, of the frames and of the live views' objects. Floors, so a
# producer rewritten into a form the read cannot type is noticed.
_STATIC_FLOOR = {"frame": 65, "shape": 27}


def test_the_producer_expressions_agree_with_the_value_types() -> None:
    """Wherever a producer's own expression says its type (`static_type`), the declared value
    type admits it, in a frame's payload and in an object inside a live view. MUTATIONS:
    `"totalSize": str(total_size)` in vaf/tools/librarian.py - red; `"loop": str(loop.loop_count)`
    in `_guard_event` (vaf/tools/coder.py) - red; declare `learn_state.batch` as `str` - red (the
    learn job's literal)."""
    off, covered = [], set()
    tables = {**PAYLOAD_FIELD_TYPES, **PAYLOAD_SHAPE_TYPES}
    for where, kind, key, value in _static_sites():
        token = tables[kind].get(key)
        if token is None or _reference(token) is not None:
            continue
        kinds = static_type(value)
        if kinds is None:
            continue
        covered.add((kind, key))
        for found in kinds.split("|"):
            if not _token_admits_static(token, found, value):
                off.append(f"{where}: {kind}.{key} = {ast.unparse(value)[:60]} is {found}, "
                           f"declared {token}")
    assert not off, (f"producers send values their declared type refuses: {off}; fix the "
                     "producer or the value type where the field is declared")
    for what, table in (("frame", PAYLOAD_FIELD_TYPES), ("shape", PAYLOAD_SHAPE_TYPES)):
        read = sum(kind in table for kind, _ in covered)
        assert read >= _STATIC_FLOOR[what], (
            f"only {read} declared fields of a {what} have a producer expression of an evident "
            f"type (floor {_STATIC_FLOOR[what]}); a producer moved into a form static_type "
            "cannot read")
