# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The session view commands on the event port (vaf/core/agent_events.py, "session view
commands"): the Workflow Runtime panel, the document panel and a piped sub-agent's output
lines are published by their producers and turned into frames by VAF's web listener, which
also carries the sub-agent status lines of the spawn, the research agent and
`vaf subagent run`.

The in-process sites are driven for real (the tools, a fake engine run, the spawn with a fake
child) and what each socket of a real manager receives is compared with the OLD direct call,
`_push_session_update` with the payload the site used to build, key by key and in order (the
`web` fixture of test_agent_events_web_sink.py). The sub-agent child and `vaf workflow`
paths are compared at the server's endpoint model, which is what the old posts went through.
"""
import ast
import base64
import contextvars
import json
import mimetypes
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import vaf.harness.web_interface as web_interface
from _value_types import assert_conforms
from test_agent_events_web_sink import ALICE, BOB, CHAT_A, _agent, _take, web  # noqa: F401 (fixture)
from vaf.core import agent_events
from vaf.core.attachment_list import document_id
from vaf.harness.web_server import SubAgentStreamUpdate, WorkflowUpdate

ROOT = Path(__file__).resolve().parents[1]
ROOM = "room-9"
VIEW_TYPES = ("workflow_start", "workflow_update", "workflow_output_stream", "workflow_done",
              "workflow_created", "workflows_list", "sidebar_documents_set",
              "editor_apply_edit", "cursor_animation", "subagent_output_stream")


@pytest.fixture
def world(monkeypatch, tmp_path):
    """A tool call of chat A in the server process, writing nowhere real."""
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setenv("VAF_LOG_DIR", str(tmp_path / "logs"))
    for key in ("VAF_IN_SUBAGENT_TERMINAL", "VAF_IN_WORKFLOW_TERMINAL", "VAF_SESSION_ID",
                "VAF_TASK_ID", "VAF_AGENT_TYPE", "VAF_ROOM_ID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("vaf.core.subagent_ipc.get_current_session_id", lambda: CHAT_A)
    return tmp_path


class _Sessions:
    """The session store of one chat, in memory."""

    def __init__(self, runtime_state):
        self.session = SimpleNamespace(id=CHAT_A, runtime_state=runtime_state)

    def load(self, session_id):
        return self.session

    def load_or_new(self, session_id, *, user_scope_id, name=None):
        return self.session

    def save(self, session, sync_state=False):
        self.session = session


def _sessions(monkeypatch, runtime_state):
    store = _Sessions(runtime_state)
    monkeypatch.setattr("vaf.core.session.SessionManager", lambda: store)
    return store


def _frame(event_type, **data):
    return {"type": event_type, **data}


# ── the sites, each: run the new code, and the frames the old code pushed ───────────────

def _editor_selection(monkeypatch, tmp_path):
    from vaf.tools.document_viewer import ReplaceEditorSelectionTool
    _sessions(monkeypatch, {"editor_selections": [{"start": 10, "end": 19}]})
    return (lambda: ReplaceEditorSelectionTool().run(selection_index=0, new_text="neuer Text"),
            lambda _: [_frame("editor_apply_edit", selectionIndex=0, newText="neuer Text",
                              start=10, end=19)])


def _editor_text(monkeypatch, tmp_path):
    from vaf.tools.document_viewer import ReplaceEditorTextTool
    _sessions(monkeypatch, {"editor_document": {"content": "Intro.\nZiel.\nEnde."}})
    return (lambda: ReplaceEditorTextTool().run(old_text="Ziel.", new_text="Neu."),
            lambda _: [_frame("editor_apply_edit", selectionIndex=-1, newText="Neu.",
                              start=7, end=12)])


def _viewer(monkeypatch, tmp_path):
    from vaf.tools.document_viewer import DocumentViewerTool
    from vaf.tools.filesystem import walk_allowed
    doc = tmp_path / "notes.txt"
    doc.write_bytes(b"hallo")
    _sessions(monkeypatch, {})
    monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file",
                        lambda self, path, **k: "hallo als Text")
    monkeypatch.setattr("vaf.memory.attachment_rag.index_session_attachments_sync",
                        lambda **k: None)
    entry = {"id": document_id(os.path.realpath(doc)), "name": "notes.txt", "content": "hallo als Text", "path": str(doc),
             "data": base64.b64encode(b"hallo").decode("ascii"),
             "mimeType": mimetypes.guess_type(str(doc))[0]}
    return (lambda: DocumentViewerTool()._open_in_viewer(walk_allowed(str(doc)).start()),
            lambda _: [_frame("sidebar_documents_set", contents=[entry], sessionId=CHAT_A)])


def _cloud(monkeypatch, tmp_path):
    import vaf.tools.cloud_storage as cloud

    class _Provider:
        def authenticate(self):
            return True

        def get_file_metadata(self, file_id):
            return SimpleNamespace(name="plan.pdf", is_folder=False, size=8,
                                   mime_type="application/pdf")

        def download_file(self, file_id, path):
            Path(path).write_bytes(b"%PDF-1.4")

    _sessions(monkeypatch, {})
    monkeypatch.setattr(cloud, "create_cloud_provider", lambda *a, **k: _Provider())
    monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file",
                        lambda self, path, **k: "Plan als Text")

    def frames(_result):
        # The file is saved with the chat, under a name that is new every time.
        [saved] = tmp_path.rglob("*_plan.pdf")
        entry = {"id": document_id("cloud:nextcloud:acc-1:f-1"),
                 "name": "plan.pdf", "content": "Plan als Text",
                 "data": base64.b64encode(b"%PDF-1.4").decode("ascii"),
                 "mimeType": "application/pdf", "path": str(saved)}
        return [_frame("sidebar_documents_set", contents=[entry], sessionId=CHAT_A)]

    return lambda: cloud._action_show_in_viewer("alice", "acc-1", "nextcloud", "f-1"), frames


def _cursor(monkeypatch, tmp_path):
    import contextlib
    from vaf.tools.learn_attached_knowledge import LearnAttachedKnowledgeTool, _split_by_pages
    content = "Seite eins"
    _sessions(monkeypatch, {"sidebar_documents": [{"name": "a.txt", "content": content}]})

    @contextlib.asynccontextmanager
    async def _db(user_scope_id=None):
        yield object()

    async def _ingest(db, **k):
        return {"created": 1}

    monkeypatch.setattr("vaf.memory.database.get_db", _db)
    monkeypatch.setattr("vaf.tools.learn_document.ingest_document_knowledge", _ingest)
    total = max(1, len(_split_by_pages(content)) or 1)
    return (lambda: LearnAttachedKnowledgeTool().run(confirm_learn=True, session_id=CHAT_A),
            lambda _: [_frame("cursor_animation", phase="start", total=total),
                       _frame("cursor_animation", phase="end")])


def _engine_run(monkeypatch):
    """The engine's run, faked: each step starts, the first prints a line, each succeeds."""
    import vaf.workflows.background as bg
    import vaf.workflows.engine as engine_mod
    monkeypatch.setattr(bg, "enabled", lambda config_get=None, authorizer=None: False)

    def execute(self, steps, **k):
        for n, step in enumerate(steps, 1):
            self.callback("start", step, n, len(steps))
            if n == 1:
                print("hallo aus dem Schritt")
            step.result, step.duration = f"R{n}a\nR{n}b", 0.5
            self.callback("success", step, n, len(steps))
        return SimpleNamespace(success=True, paused=False, error=None, final_output="ok",
                               outputs={}, steps=steps)

    monkeypatch.setattr(engine_mod.WorkflowEngine, "execute", execute)


# Two steps: a temporary plan of one step is refused before it runs.
_STEPS = [{"tool": "web_search", "input": "Wetter", "description": "Wetter suchen"},
          {"tool": "write_file", "input": "{step_1_output}", "description": "Speichern"}]


def _run_frames(wid, name):
    frames = [_frame("workflow_start", workflowId=wid, name=name, steps=[
        {"id": f"step-{n}", "name": s["description"], "type": "tool", "status": "idle"}
        for n, s in enumerate(_STEPS, 1)])]
    for n, s in enumerate(_STEPS, 1):
        progress = int(n / len(_STEPS) * 100)
        frames += [_frame("workflow_update", stepId=f"step-{n}", status="running",
                          progress=progress),
                   _frame("workflow_output_stream", workflowId=wid,
                          line=f"─── Step {n}/2: {s['description']} [{s['tool']}] ───")]
        if n == 1:
            frames.append(_frame("workflow_output_stream", workflowId=wid,
                                 line="hallo aus dem Schritt"))
        frames += [_frame("workflow_update", stepId=f"step-{n}", status="success",
                          progress=progress),
                   _frame("workflow_output_stream", workflowId=wid, line=f"R{n}a"),
                   _frame("workflow_output_stream", workflowId=wid, line=f"R{n}b"),
                   _frame("workflow_output_stream", workflowId=wid,
                          line=f"✓ Schritt {n}/2 abgeschlossen (0.5s)")]
    return frames + [_frame("workflow_done", workflowId=wid, success=True, error="")]


def _fixed_uuid(monkeypatch, module):
    monkeypatch.setattr(module, "uuid", SimpleNamespace(
        uuid4=lambda: SimpleNamespace(hex="0123456789abcdef")))


def _run_temp(monkeypatch, tmp_path):
    import vaf.tools.agent_workflow_builder as awb
    _engine_run(monkeypatch)
    _fixed_uuid(monkeypatch, awb)
    tool = awb.AgentWorkflowBuilderTool()
    tool._agent = _agent(tools={}, _current_username="alice")
    monkeypatch.setattr(tool, "_collect_tools",
                        lambda: {"web_search": object(), "write_file": object()})
    return (lambda: tool.run(action="run_temp", name="Suche", _agent=tool._agent,
                             steps=[dict(s) for s in _STEPS]),
            lambda _: _run_frames("tmp-01234567", "Suche"))


def _saved_run(monkeypatch, tmp_path):
    import vaf.tools.workflow_executor as executor
    import vaf.workflows.templates as templates_mod
    _engine_run(monkeypatch)
    _fixed_uuid(monkeypatch, executor)
    template = {"name": "Tagesbericht", "variables": {}, "defaults": {},
                "steps": [dict(s) for s in _STEPS]}
    monkeypatch.setattr(templates_mod, "get_template",
                        lambda wid: template if wid == "tagesbericht" else None)

    class _Ipc:
        def __getattr__(self, name):
            return {"has_live_task": lambda *a: False, "create_task": lambda **k: "tid-1",
                    "claim_task_slot": lambda *a: True, "consume_result": lambda *a: None,
                    }.get(name, lambda *a, **k: None)

    monkeypatch.setattr("vaf.core.subagent_ipc.get_ipc", lambda: _Ipc())
    agent = _agent(tools={"web_search": object(), "write_file": object()})
    return (lambda: executor.ExecuteWorkflowTool().run(workflow_id="tagesbericht",
                                                       variables={}, _agent=agent),
            lambda _: _run_frames("wf-01234567", "Tagesbericht"))


def _saved_workflow(monkeypatch, tmp_path):
    import vaf.tools.agent_workflow_builder as awb
    import vaf.workflows.templates as templates_mod
    listed = [{"id": "mein_ablauf", "name": "Mein Ablauf"}]
    monkeypatch.setattr(templates_mod, "reload_workflows", lambda: None)
    monkeypatch.setattr(templates_mod, "list_templates", lambda: [dict(x) for x in listed])
    tool = awb.AgentWorkflowBuilderTool()
    tool._agent = _agent()
    monkeypatch.setattr(tool, "_is_admin", lambda: True)
    monkeypatch.setattr(tool, "_collect_tools", lambda: {"web_search": object()})
    run = lambda: tool.run(action="create", workflow_id="mein_ablauf", name="Mein Ablauf",
                           steps=[{"tool": "web_search", "input": "Wetter",
                                   "description": "Wetter"}])
    return (run, lambda _: [
        _frame("workflow_start", workflowId="mein_ablauf", name="Mein Ablauf",
               steps=[{"id": "step-1", "name": "Wetter", "type": "tool", "status": "idle"}]),
        _frame("workflow_output_stream", workflowId="mein_ablauf",
               line="✓ Saved: ~/.vaf/workflows/mein_ablauf.py"),
        _frame("workflow_update", stepId="step-1", status="success", progress=100),
        _frame("workflow_created", workflow_id="mein_ablauf"),
        _frame("workflows_list", workflows=[dict(x) for x in listed])])


_SITES = {"replace_editor_selection": _editor_selection, "replace_editor_text": _editor_text,
          "document_viewer": _viewer, "cloud_storage": _cloud,
          "learn_attached_knowledge": _cursor, "run_temp": _run_temp,
          "execute_workflow": _saved_run, "create_agent_workflow": _saved_workflow}


@pytest.mark.parametrize("room", [False, True], ids=["chat", "room-ordered-task"])
@pytest.mark.parametrize("site", sorted(_SITES))
def test_each_view_site_sends_the_old_frame(web, world, monkeypatch, site, room):
    """Each in-process producer, run for real inside a tool call: every socket receives the
    text the old direct call sent (type, fields and their order, `sessionId`, and the room
    lane of a chat whose task a room ordered), frame after frame in the same order.
    MUTATION: reorder `selectionIndex`/`newText` in the editor tool, build the listener's
    payload as `{**data, "type": t}`, deliver a view command with `push_update`, or drop the
    sidebar's `contents` - red."""
    if room:
        monkeypatch.setattr(web, "room_route_for_session",
                            lambda sid: (ROOM, ALICE) if sid == CHAT_A else None)
    run_new, old_frames = _SITES[site](monkeypatch, world)
    with agent_events.producing(_agent()):
        result = run_new()
    after = _take(web)
    # Every frame a socket got keeps its declared value types (tests/_value_types.py): the
    # Workflow Runtime panel's step status is one of the four the page knows.
    for raw in after["a"]:
        assert_conforms(json.loads(raw))
    for payload in old_frames(result):
        web._push_session_update(CHAT_A, payload)
    before = _take(web)
    assert before["a"], "the old call reached nobody: the case proves nothing"
    assert after == before, (site, before, after)
    assert bool(before["a2"]) is room, "a room-ordered task reaches the owner's other tabs"


def test_the_sites_hand_their_chat_to_the_port_without_a_listener(world, monkeypatch):
    """Nothing breaks when nobody listens (an application without VAF's web interface): the
    tools answer as they do with one. The control of the comparison above."""
    monkeypatch.setattr(agent_events, "_listeners", ())
    run_new, _ = _editor_selection(monkeypatch, world)
    assert run_new().startswith("Sent the edit to the Document Editor of this chat")


# ── every publish names its chat ──────────────────────────────────────────────────────

_PRODUCERS = ("vaf/tools/agent_workflow_builder.py", "vaf/tools/workflow_executor.py",
              "vaf/tools/document_viewer.py", "vaf/tools/cloud_storage.py",
              "vaf/tools/learn_attached_knowledge.py", "vaf/tools/research_agent.py",
              "vaf/core/platform.py", "vaf/cli/cmd/subagent.py", "vaf/cli/cmd/workflow.py")


def test_every_view_publish_names_its_chat():
    """A view command belongs to the chat its producer resolved, never to whatever the
    producing agent serves when the event is stamped. MUTATION: drop `session_id=` from the
    learning cursor's publish - red."""
    for rel in _PRODUCERS:
        calls = [n for n in ast.walk(ast.parse((ROOT / rel).read_bytes()))
                 if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "publish"]
        assert calls, f"{rel}: no publish left, the scan proves nothing"
        for call in calls:
            assert "session_id" in {k.arg for k in call.keywords}, f"{rel}:{call.lineno}"


# ── what the masking withholds or hides ───────────────────────────────────────────────

_SAMPLE = {"workflow_start": {"workflowId": "w", "name": "n", "steps": []},
           "workflow_update": {"stepId": "step-1", "status": "running", "progress": 1},
           "workflow_output_stream": {"workflowId": "w", "line": "l"},
           "workflow_done": {"workflowId": "w", "success": True, "error": ""},
           "workflow_created": {"workflow_id": "w"}, "workflows_list": {"workflows": []},
           "sidebar_documents_set": {"contents": []},
           "editor_apply_edit": {"selectionIndex": 0, "newText": "x", "start": 0, "end": 1},
           "cursor_animation": {"phase": "start", "total": 1},
           "subagent_output_stream": {"taskId": "t", "line": "l"}}


def test_withheld_view_commands_are_not_sent(web, monkeypatch):
    """A view command whose data the masking withheld (`{}`) is not sent: an attachment list
    without `contents` would clear the chat's panel. MUTATION: drop the
    `sidebar_documents_set` row of `_REQUIRED_FIELD` - red."""
    assert set(_SAMPLE) == set(VIEW_TYPES)
    for event_type, data in _SAMPLE.items():
        agent_events.publish(None, event_type, data, session_id=CHAT_A)
        assert _take(web)["a"], f"the control: {event_type} is sent"
    monkeypatch.setattr(agent_events, "_hidden", lambda agent, data, session_id: {})
    for event_type, data in _SAMPLE.items():
        agent_events.publish(None, event_type, data, session_id=CHAT_A)
        assert all(v == [] for v in _take(web).values()), event_type


def test_a_view_command_hides_a_typed_credential(web, world, monkeypatch):
    """A password typed in the chat does not reach its workflow output or the text of its
    attached documents; the attachment list stored in the session keeps the real text.
    MUTATION: deliver the event's data captured before `_hidden` - red."""
    import vaf.core.forget_secrets as fs
    monkeypatch.setattr(fs, "_by_session", {})
    monkeypatch.setattr(fs, "_held_by_session", {})
    value = "hunter2-geheim-2026"
    assert fs.hold_typed(CHAT_A, f"Mein FTP-Passwort ist {value}, speicher es bitte")
    run_new, _ = _viewer(monkeypatch, world)
    monkeypatch.setattr("vaf.tools.librarian.LibrarianTool._read_file",
                        lambda self, path, **k: f"Zugang: {value}")
    store = _sessions(monkeypatch, {})
    run_new()
    agent_events.publish(None, "workflow_output_stream",
                         {"workflowId": "w", "line": f"login with {value}"}, session_id=CHAT_A)
    frames = [json.loads(x) for x in _take(web)["a"]]
    assert [f["type"] for f in frames] == ["sidebar_documents_set", "workflow_output_stream"]
    assert frames[0]["contents"][0]["content"] == "Zugang: [redacted]"
    assert frames[1]["line"] == "login with [redacted]"
    assert store.session.runtime_state["sidebar_documents"][0]["content"] == f"Zugang: {value}"


def test_a_padded_chat_id_is_masked_with_its_chat(web, monkeypatch):
    """The listener strips the chat id before it delivers, so a padded id reaches the chat it
    names; the masking looks the chat's held values up under the same stripped id.
    MUTATION: drop the strip in `agent_events._hidden` - red (the line arrives unmasked)."""
    import vaf.core.forget_secrets as fs
    monkeypatch.setattr(fs, "_by_session", {})
    monkeypatch.setattr(fs, "_held_by_session", {})
    value = "hunter2-geheim-2026"
    assert fs.hold_typed(CHAT_A, f"Mein FTP-Passwort ist {value}, speicher es bitte")
    agent_events.publish(None, "workflow_output_stream",
                         {"workflowId": "w", "line": f"login with {value}"},
                         session_id=f"  {CHAT_A} ")
    out = _take(web)
    assert [json.loads(x)["line"] for x in out["a"]] == ["login with [redacted]"]
    assert out["b"] == []


# ── a process without the server loop: the CLI children ──────────────────────────────

@pytest.fixture
def child(monkeypatch):
    """A sub-agent child or `vaf workflow`: the child flag, no server loop, and every post
    and relay recorded instead of sent."""
    m = object.__new__(web_interface.WebInterfaceManager)
    m.initialized = False
    m.__init__()
    m._server_loop = None
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: m)
    monkeypatch.setattr(m, "room_route_for_session", lambda sid: None)
    monkeypatch.setattr(agent_events, "_listeners", (web_interface._deliver_agent_event,))
    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", "1")
    monkeypatch.delenv("VAF_ROOM_ID", raising=False)
    web_interface.LOCAL_API_DOWN.reached(web_interface.internal_api_base())
    sent, relayed = [], []
    monkeypatch.setattr(web_interface, "send",
                        lambda path, payload, timeout, base=None: sent.append((path, payload)))
    monkeypatch.setattr(web_interface, "relay", lambda payload, **k: relayed.append(payload))
    return SimpleNamespace(sent=sent, relayed=relayed)


def _workflow_runner_frames():
    """What `vaf workflow run` publishes for a run, as its `send_web_update` calls build it:
    start, a step's update, its output lines, and the end, failed then successful."""
    steps = [{"id": "step-1", "name": "Wetter", "type": "tool", "status": "idle"}]
    frames = [("workflow_start", {"workflowId": "w1", "name": "Tagesbericht", "steps": steps}),
              ("workflow_update", {"stepId": "step-1", "status": "running", "progress": 100})]
    frames += [("workflow_output_stream", {"workflowId": "w1", "line": f"Zeile {i}"})
               for i in range(50)]
    frames += [("workflow_done", {"workflowId": "w1", "success": False, "error": "kaputt"}),
               ("workflow_done", {"workflowId": "w1", "success": True, "error": ""})]
    return frames


@pytest.fixture
def workflow_cli(monkeypatch):
    """`vaf workflow run` driven for real around a fake engine: one step, every publish
    recorded, nothing written, spawned or exited, and the process state it sets restored."""
    import sys

    import vaf.cli.cmd.workflow as wf_cli
    for key in ("VAF_AGENT_TYPE", "VAF_IN_SUBAGENT_TERMINAL", "VAF_IN_WORKFLOW_TERMINAL"):
        monkeypatch.setenv(key, "")
    monkeypatch.delenv("VAF_PARENT_CWD", raising=False)
    monkeypatch.setenv("VAF_SESSION_ID", "web-chat-w")
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", sys.stderr)
    monkeypatch.setattr(wf_cli, "MirroredStdout", lambda stream, callback, **k: stream)
    ended = []
    monkeypatch.setattr(wf_cli, "finish_terminal", lambda **kw: ended.append(kw))
    monkeypatch.setattr("vaf.core.subagent_debug.get_subagent_logger_from_env",
                        lambda *a, **k: None)
    monkeypatch.setattr("vaf.core.subagent_ipc.set_current_session_id", lambda sid: None)
    monkeypatch.setattr("vaf.cli.web_listener.install_web_listener", lambda: None)
    monkeypatch.setattr("vaf.workflows.templates.get_template",
                        lambda name: {"name": "Tagesbericht", "steps": [], "variables": {},
                                      "defaults": {}})
    monkeypatch.setattr("vaf.tools.agent_workflow_builder.agent_workflow_refusal",
                        lambda *a: None)
    step = SimpleNamespace(description="Wetter", tool="web_search", status=None,
                           validate=False)
    monkeypatch.setattr("vaf.workflows.engine.create_workflow", lambda template: [step])
    monkeypatch.setattr("vaf.workflows.tool_overlay.workflow_primitives", lambda: {"t": 1})
    monkeypatch.setattr("vaf.workflows.background.identity_for_child", lambda sid: {})
    outcome = {}

    class _Engine:
        def __init__(self, tools, callback=None, **identity):
            self.callback = callback

        def execute(self, steps, variables=None):
            self.callback("start", steps[0], 1, 1)
            self.callback("success", steps[0], 1, 1)
            return outcome["result"]

    monkeypatch.setattr("vaf.workflows.engine.WorkflowEngine", _Engine)
    published = []
    monkeypatch.setattr(agent_events, "publish",
                        lambda agent, event_type, data, **kw: published.append(
                            (event_type, dict(data), kw)))

    def run(result):
        outcome["result"] = result
        published.clear()
        wf_cli.run_workflow(workflow_id="w1", variables="{}", task_id=None,
                            no_auto_close=False)
        return list(published)

    return SimpleNamespace(run=run, ended=ended)


@pytest.mark.parametrize("success", [True, False])
def test_the_workflow_runner_publishes_the_panel_frames(workflow_cli, success):
    """`vaf workflow run`'s own `send_web_update` calls, as the run makes them: the start
    with its steps, a step's updates and the end with `success` True or False and its
    error, each for the chat, in this order. MUTATION: `"success": success or None` in
    vaf/cli/cmd/workflow.py - red."""
    result = SimpleNamespace(paused=False, success=success, error=None if success else "kaputt",
                             final_output="fertig", outputs={})
    published = workflow_cli.run(result)
    for event_type, data, _kw in published:
        assert_conforms(data, event_type)
    chat = {"session_id": "web-chat-w"}
    assert published == [
        ("workflow_start", {"workflowId": "w1", "name": "Tagesbericht",
                            "steps": [{"id": "step-1", "name": "Wetter", "type": "tool",
                                       "status": "idle"}]}, chat),
        ("workflow_update", {"stepId": "step-1", "status": "running", "progress": 100}, chat),
        ("workflow_update", {"stepId": "step-1", "status": "success", "progress": 100}, chat),
        ("workflow_done", {"workflowId": "w1", "success": success,
                           "error": "" if success else "Workflow failed"}, chat)]
    assert type(published[-1][1]["success"]) is bool
    assert workflow_cli.ended[-1]["success"] is success


def test_a_child_posts_its_workflow_frames_through_the_fallback(child):
    """`vaf workflow run` (the child flag set, no server loop): each frame is posted at once,
    on the publishing thread, to /api/subagent/stream, never relayed, and arrives there with
    the fields and values the old /api/workflow/update body had after its model dump,
    `success` False and True included. MUTATION: route view commands through
    `_deliver_live_view` (the relay) - red."""
    frames = _workflow_runner_frames()
    for count, (event_type, data) in enumerate(frames, 1):
        agent_events.publish(None, event_type, data, session_id="web-chat-w")
        assert len(child.sent) == count, "posted on the publishing thread, before publish returns"
    assert child.relayed == []
    assert {path for path, _ in child.sent} == {"/api/subagent/stream"}
    for (event_type, data), (_, body) in zip(frames, child.sent):
        old = WorkflowUpdate(**{"type": event_type, **data, "sessionId": "web-chat-w"})
        assert (SubAgentStreamUpdate(**body).dict(exclude_none=True)
                == old.model_dump(exclude_none=True)), event_type


def test_view_commands_keep_their_order(child):
    """A workflow's start, its 50 lines and its end arrive in publish order, posted one by one
    from a child. MUTATION: deliver view commands with `relay()` - red."""
    frames = _workflow_runner_frames()
    for event_type, data in frames:
        agent_events.publish(None, event_type, data, session_id="web-chat-w")
    assert child.relayed == []
    assert [(b["type"], b.get("line")) for _, b in child.sent] == [
        (t, d.get("line")) for t, d in frames]


def test_view_commands_keep_their_order_in_the_server(web, monkeypatch):
    """The same stream inside the server (no child flag), on the chat's socket."""
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    relayed = []
    monkeypatch.setattr(web_interface, "relay", lambda payload, **k: relayed.append(payload))
    frames = _workflow_runner_frames()
    for event_type, data in frames:
        agent_events.publish(None, event_type, data, session_id=CHAT_A)
    got = [json.loads(x) for x in _take(web)["a"]]
    assert relayed == []
    assert [(f["type"], f.get("line")) for f in got] == [(t, d.get("line")) for t, d in frames]


def test_a_child_reaches_the_same_account_as_the_server_on_a_task_route(web, monkeypatch):
    """A chat whose task was ordered by a room hosted by ANOTHER account: inside the server a
    view command reaches the chat's owner (the task route), and from a process without the
    server loop (`vaf workflow run`) its post reaches the same owner through the real endpoint,
    with every field the server would have sent, for each of the ten types. MUTATION: keep
    `roomId` in the route branch's fallback post - red (the room's host gets it instead)."""
    import asyncio

    import vaf.harness.web_server as ws_mod
    route = lambda sid: (ROOM, ALICE) if sid == CHAT_A else None  # noqa: E731
    monkeypatch.setattr(web, "room_route_for_session", route)
    monkeypatch.setattr(web, "room_owner_scope", lambda rid: BOB if rid == ROOM else None)
    monkeypatch.setattr(ws_mod, "manager", web)
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    monkeypatch.delenv("VAF_ROOM_ID", raising=False)
    in_server = {}
    for event_type, data in _SAMPLE.items():
        agent_events.publish(None, event_type, dict(data), session_id=CHAT_A)
        out = _take(web)
        assert out["b"] == [] and out["a"] and out["a2"], event_type
        in_server[event_type] = json.loads(out["a"][0])

    child_web = object.__new__(web_interface.WebInterfaceManager)
    child_web.initialized = False
    child_web.__init__()
    child_web._server_loop = None
    monkeypatch.setattr(child_web, "room_route_for_session", route)
    monkeypatch.setattr(web_interface, "get_web_interface", lambda: child_web)
    monkeypatch.setenv("VAF_IN_SUBAGENT_TERMINAL", "1")
    web_interface.LOCAL_API_DOWN.reached(web_interface.internal_api_base())
    posted = []

    def to_endpoint(path, payload, timeout, base=None):
        posted.append(payload)
        asyncio.run(ws_mod.receive_subagent_stream(SubAgentStreamUpdate(**payload), _caller={}))

    monkeypatch.setattr(web_interface, "send", to_endpoint)
    for event_type, data in _SAMPLE.items():
        agent_events.publish(None, event_type, dict(data), session_id=CHAT_A)
        out = _take(web)
        assert out["b"] == [], f"{event_type} reached the room's host, not the chat's owner"
        assert [json.loads(x) for x in out["a"]] == [in_server[event_type]], event_type
        assert len(out["a2"]) == 1, event_type
    assert len(posted) == len(_SAMPLE)


@pytest.mark.parametrize("task_id", ["t-1", ""])
@pytest.mark.parametrize("status,presence", [("Completed successfully", "idle"),
                                             ("ERROR: boom", "error")])
def test_the_child_status_line_is_relayed_as_before(child, task_id, status, presence):
    """`vaf subagent run`'s completion and error lines: relayed (as every live view of a
    child), and what the server's model makes of it is what it made of the old post.
    MUTATION: post it synchronously again - red."""
    from vaf.cli.cmd.subagent import _publish_window_line
    _publish_window_line("web-chat-w", task_id, "coding_agent", status, presence)
    old = {"type": "subagent_update", "sessionId": "web-chat-w", "taskId": task_id or None,
           "agentName": "Coding Agent", "status": status, "presence": presence}
    assert child.sent == [] and len(child.relayed) == 1
    assert "taskId" in child.relayed[0] or not task_id
    assert (SubAgentStreamUpdate(**child.relayed[0]).dict(exclude_none=True)
            == SubAgentStreamUpdate(**old).dict(exclude_none=True))


@pytest.mark.parametrize("task_id", ["t-1", ""])
def test_research_progress_in_a_child_is_relayed_as_before(child, task_id):
    from vaf.tools.research_agent import _publish_progress
    _publish_progress("web-chat-w", task_id, "[1/3] Quellen suchen", "idle")
    old = {"type": "subagent_update", "sessionId": "web-chat-w", "taskId": task_id or None,
           "agentName": "Research Agent", "status": "[1/3] Quellen suchen", "presence": "idle"}
    if task_id:
        old["steps"] = [{"id": task_id, "title": "Research Agent", "description": "Completed",
                         "status": "completed", "actions": []}]
    assert len(child.relayed) == 1
    assert (SubAgentStreamUpdate(**child.relayed[0]).dict(exclude_none=True)
            == SubAgentStreamUpdate(**old).dict(exclude_none=True))


def test_research_progress_in_the_server_sends_no_null_task(web, monkeypatch):
    """Inside the server the line is pushed directly, no longer through the endpoint whose
    model dump dropped an empty `taskId`: it carries the same fields and values the endpoint
    delivered, and no key with a None value. MUTATION: keep `"taskId": None` - red."""
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    from vaf.tools.research_agent import _publish_progress
    _publish_progress(CHAT_A, "", "Starting research: Solar", "online")
    got = [json.loads(x) for x in _take(web)["a"]]
    old = {"type": "subagent_update", "sessionId": CHAT_A, "taskId": None,
           "agentName": "Research Agent", "status": "Starting research: Solar",
           "presence": "online"}
    assert got == [SubAgentStreamUpdate(**old).dict(exclude_none=True)]
    assert None not in got[0].values()


# The two window lines' bytes, `json.dumps(event.data)`, as the dict-building versions sent
# them before each became a literal at its publish. Key order is the in-process wire's byte
# order (`{"type", **data}`).
_STEP = ('[{"id": "t-1", "title": "Research Agent", "description": "Completed", '
         '"status": "completed", "actions": []}]')
_WINDOW_LINE_BYTES = [
    ("window", ("t-1", "coding_agent", "Completed successfully", "idle"),
     '{"taskId": "t-1", "agentName": "Coding Agent", "status": "Completed successfully", '
     '"presence": "idle"}'),
    ("window", ("", "coding_agent", "ERROR: boom", "error"),
     '{"agentName": "Coding Agent", "status": "ERROR: boom", "presence": "error"}'),
    ("window", ("t-1", None, "x", "online"),
     '{"taskId": "t-1", "agentName": "Sub-Agent", "status": "x", "presence": "online"}'),
    ("research", ("t-1", "[1/3] Quellen suchen", "online"),
     '{"taskId": "t-1", "agentName": "Research Agent", "status": "[1/3] Quellen suchen", '
     '"presence": "online"}'),
    ("research", ("t-1", "[1/3] Quellen suchen", "idle"),
     '{"taskId": "t-1", "agentName": "Research Agent", "status": "[1/3] Quellen suchen", '
     '"presence": "idle", "steps": ' + _STEP + '}'),
    ("research", ("", "[1/3] Quellen suchen", "online"),
     '{"agentName": "Research Agent", "status": "[1/3] Quellen suchen", "presence": "online"}'),
    ("research", ("", "[1/3] Quellen suchen", "idle"),
     '{"agentName": "Research Agent", "status": "[1/3] Quellen suchen", "presence": "idle"}'),
]


@pytest.mark.parametrize("line,args,wire", _WINDOW_LINE_BYTES)
def test_the_window_lines_keep_their_bytes(monkeypatch, line, args, wire):
    """`_publish_window_line` and `_publish_progress` publish a literal at each call, so the
    field guard reads their keys; the bytes and key order are what they sent before.
    MUTATIONS: swap "status" and "presence" in vaf/cli/cmd/subagent.py's literal - red; put
    `steps` before `presence` in vaf/tools/research_agent.py - red."""
    heard = []
    monkeypatch.setattr(agent_events, "_listeners", ())
    agent_events.add_event_listener(
        lambda e: heard.append(e) if e.type == "subagent_update" else None)
    if line == "window":
        from vaf.cli.cmd.subagent import _publish_window_line
        _publish_window_line("web-chat-w", *args)
    else:
        from vaf.tools.research_agent import _publish_progress
        _publish_progress("web-chat-w", *args)
    assert len(heard) == 1
    assert json.dumps(heard[0].data) == wire


# ── the spawn's feed in the parent ─────────────────────────────────────────────────────

class _Proc:
    pid = 4243
    returncode = 0

    def __init__(self, lines):
        self.stdout = iter(lines)

    def wait(self, timeout=None):
        return 0


def _spawn(monkeypatch, extra_env, lines=("[Coder] schreibe index.html\n", "fertig\n")):
    """The real piped spawn with a fake child that prints `lines`; returns once every thread
    the spawn started (the pipe reader and the parent's feed) has ended."""
    import subprocess

    from vaf.core.platform import Platform
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Proc(list(lines)))
    monkeypatch.setattr(Platform, "open_new_terminal", Platform._real_open_new_terminal)
    monkeypatch.setattr(Platform, "register_webui_subagent_process", lambda **k: None)
    monkeypatch.setattr(Platform, "unregister_webui_subagent_process", lambda pid: None)
    started, real_thread = [], threading.Thread

    class _Recorded(real_thread):
        def start(self):
            started.append(self)
            super().start()

    monkeypatch.setattr(threading, "Thread", _Recorded)
    try:
        ok = Platform.open_new_terminal(["vaf", "subagent", "run", "coding_agent"],
                                        extra_env={"VAF_SPAWN_MODE": "piped", **extra_env})
        # In start order: the feed thread starts the reader before it ends, so the list is
        # complete once the feed thread has been joined.
        index = 0
        while index < len(started):
            started[index].join(10)
            assert not started[index].is_alive(), "a spawn thread did not end"
            index += 1
    finally:
        monkeypatch.setattr(threading, "Thread", real_thread)
    assert len(started) == 2, started
    return ok


def _in_room_turn(monkeypatch, body):
    """`body` inside a tool call of a room turn that holds no chat, as the runner runs it."""
    from vaf.core.subagent_ipc import set_current_room_id, set_current_session_id
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    agent = _agent(current_session_id=None, _room_turn={"room_id": ROOM})

    def run():
        set_current_room_id(ROOM)
        set_current_session_id(None)
        with agent_events.producing(agent):
            return body()

    return contextvars.copy_context().run(run)


@pytest.mark.parametrize("agent_type", ["coding_agent", ""])
def test_the_spawn_feed_reaches_a_chat(web, world, monkeypatch, agent_type):
    """With a chat: the spawning thread's first line and the stream thread's lines and its
    last line, each with its keys as the endpoint delivered them (an empty one left out, no
    None). MUTATION: send an output line's unknown agent type as None - red."""
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    assert _spawn(monkeypatch, {"VAF_SESSION_ID": CHAT_A, "VAF_TASK_ID": "t-1",
                                "VAF_AGENT_TYPE": agent_type})
    got = [json.loads(x) for x in _take(web)["a"]]
    assert [(f["type"], f.get("status") or f.get("line")) for f in got] == [
        ("subagent_update", "Running sub-agent task..."),
        ("subagent_output_stream", "[Coder] schreibe index.html"),
        ("subagent_output_stream", "fertig"),
        ("subagent_update", "Completed")]
    known = {"agentType": agent_type} if agent_type else {}
    assert got[1] == {"type": "subagent_output_stream", "taskId": "t-1", **known,
                      "line": "[Coder] schreibe index.html", "sessionId": CHAT_A}
    assert all(None not in f.values() for f in got)


def test_a_null_setting_reaches_the_window_as_null(web, world, monkeypatch):
    """`model` and `provider` of the spawn's first window line are read from the configuration
    as stored, and a settings save stores a null as sent (no lane checks the value). Through the
    real piped spawn with a fake child, a null `provider` and `model` reach the chat's socket as
    null, within their declared value types. No model, agent or child process starts.
    MUTATIONS: declare `subagent_update.provider` as `str` - red; `model` as `str` - red."""
    from vaf.core.config import Config

    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    stored = {**Config.DEFAULTS, "provider": None, "model": None}
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: dict(stored)))
    assert _spawn(monkeypatch, {"VAF_SESSION_ID": CHAT_A, "VAF_TASK_ID": "t-1",
                                "VAF_AGENT_TYPE": "coding_agent"}, lines=("fertig\n",))
    got = [json.loads(x) for x in _take(web)["a"]]
    first = got[0]
    assert first["type"] == "subagent_update" and first["status"] == "Running sub-agent task..."
    assert first["provider"] is None and first["model"] is None, first
    for frame in got:
        assert_conforms(frame)


def test_the_spawn_feed_sends_each_line_as_written(web, world, monkeypatch):
    """No engine module paints a panel, so a child's stdout is lines: a line that starts like
    a box border or a side line, or reads like a scroll indicator, is a line the child said.
    The feed scraped such lines out of the coder's drawn panel before, and a burst of lines
    that scrolled out of its box within one frame was never shown.
    MUTATION: restore `_box_border_re` and its skip - red."""
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    lines = ("│ boxed │\n", "╭── top\n", "... (3 lines above)\n", "plain\n")
    assert _spawn(monkeypatch, {"VAF_SESSION_ID": CHAT_A, "VAF_TASK_ID": "t-1",
                                "VAF_AGENT_TYPE": "coding_agent"}, lines=lines)
    got = [json.loads(x) for x in _take(web)["a"]]
    assert [f["line"] for f in got if f["type"] == "subagent_output_stream"] == [
        "│ boxed │", "╭── top", "... (3 lines above)", "plain"]


def test_the_spawn_feed_reaches_a_room_without_a_chat(web, world, monkeypatch):
    """A room turn with no chat spawns a sub-agent: its output lines and its last status line,
    published from the stream thread long after the spawning call returned, reach the room's
    proven tenant with `roomId`, and nobody else. MUTATION: start `_stream_output` on a bare
    thread (without `copy_context`) - red."""
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    monkeypatch.setattr(web, "room_audience", lambda room: ALICE if room == ROOM else None)
    assert _in_room_turn(monkeypatch, lambda: _spawn(
        monkeypatch, {"VAF_TASK_ID": "t-1", "VAF_AGENT_TYPE": "coding_agent"}))
    out = _take(web)
    got = [json.loads(x) for x in out["a"]]
    assert [(f["type"], f.get("status") or f.get("line")) for f in got] == [
        ("subagent_output_stream", "[Coder] schreibe index.html"),
        ("subagent_output_stream", "fertig"),
        ("subagent_update", "Completed")]
    assert {f.get("roomId") for f in got} == {ROOM}
    assert all("sessionId" not in f for f in got)
    assert out["b"] == [], "another account's connection gets nothing"


@pytest.mark.parametrize("room", [None, "room-unproven"])
def test_a_spawn_with_no_address_sends_nothing(web, world, monkeypatch, room):
    """Neither a chat nor a room whose tenant can be proven: nothing is sent, never to every
    connection. MUTATION: let the listener's chatless branch fall to `push_update` - red."""
    monkeypatch.delenv("VAF_IN_SUBAGENT_TERMINAL", raising=False)
    monkeypatch.delenv("VAF_SESSION_ID", raising=False)
    monkeypatch.setattr(web, "room_audience", lambda r: None)
    heard = []
    agent_events.add_event_listener(heard.append)
    try:
        if room:
            from vaf.core.subagent_ipc import set_current_room_id
            agent = _agent(current_session_id=None, _room_turn={"room_id": room})

            def run():
                set_current_room_id(room)
                with agent_events.producing(agent):
                    return _spawn(monkeypatch, {"VAF_TASK_ID": "t-1"})

            assert contextvars.copy_context().run(run)
        else:
            _spawn(monkeypatch, {"VAF_TASK_ID": "t-1"})
    finally:
        agent_events.remove_event_listener(heard.append)
    assert all(v == [] for v in _take(web).values())
    assert bool(heard) is bool(room), "the control: a room's feed is published, then dropped"
