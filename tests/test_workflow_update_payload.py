# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Nothing a subprocess sends to the browser may be dropped on the way through.

A subprocess reaches the Web UI through two endpoints, each a model the payload is parsed into
and re-serialised from for the broadcast: POST /api/workflow/update (`WorkflowUpdate`: the
files and documents a tool announces, and a created file's record) and POST
/api/subagent/stream (`SubAgentStreamUpdate`: the live views and, since they are events of the
port, the Workflow Runtime panel's frames of `vaf workflow`). A field a model drops there is
gone without a trace.

That is the CLAUDE.md Rule-2 field-forwarding trap, and it has now cost three fields. In
page.tsx it ate `diffs` and `activity`. Here it ate `success`: the model never declared it,
so every `workflow_done` from the separate workflow runner reached the browser without it,
and the panel - which reads `data.success ? 'completed' : 'failed'` - showed FAILED for a run
whose steps were all green and whose document had been written (live, 2026-07-20, verified in
the child's own event log: workflow_execute_end success=True). `line` was missing too, so a
mirrored output line from a subprocess arrived empty.

Pinned here: every field the workflow runner publishes survives the model of the endpoint it
reaches, `success` in both directions, and both models accept unknown fields instead of
dropping them.
"""
import ast
import re
from pathlib import Path

from vaf.harness.web_server import SubAgentStreamUpdate, WorkflowUpdate

_REPO = Path(__file__).resolve().parents[1]

# The separate workflow runner: its `send_web_update(<type>, {...})` publishes on the event
# port, and the web listener of that process (no server loop) posts each frame to
# /api/subagent/stream, where SubAgentStreamUpdate parses it.
_PRODUCER = "vaf/cli/cmd/workflow.py"
_EVENT_TYPES = {"workflow_start", "workflow_update", "workflow_output_stream", "workflow_done"}
# A value of each field's own kind, to round-trip through the model.
_SAMPLE = {"workflowId": "w", "name": "n", "steps": [{"id": "step-1"}], "stepId": "step-1",
           "status": "running", "progress": 50, "line": "[Research] 1/8", "success": False,
           "error": ""}


def _source(rel: str) -> str:
    # Normalise line endings: git can check these files out with CRLF on the Windows CI
    # runner, and a pattern like ")\n" then finds nothing because a \r sits in between.
    # That is a real CI failure, not a hypothetical (2026-07-20).
    return (_REPO / rel).read_bytes().decode("utf-8").replace("\r\n", "\n")


def _published(rel: str) -> dict:
    """{event type: the keys of its data} for every `send_web_update("<type>", {...})`."""
    out = {}
    for node in ast.walk(ast.parse(_source(rel))):
        if (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "send_web_update"
                and len(node.args) == 2 and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[1], ast.Dict)):
            keys = {k.value for k in node.args[1].keys if isinstance(k, ast.Constant)}
            out.setdefault(node.args[0].value, set()).update(keys)
    return out


def test_every_field_the_workflow_runner_publishes_survives_its_endpoint():
    """MUTATION: drop extra="allow" from SubAgentStreamUpdate (`success` and `error` are carried
    by it), or declare `progress` as a string - red."""
    published = _published(_PRODUCER)
    assert set(published) == _EVENT_TYPES, published
    for event_type, keys in published.items():
        assert keys <= set(_SAMPLE), f"{event_type}: give {keys - set(_SAMPLE)} a sample"
        body = {"type": event_type, "sessionId": "s", **{k: _SAMPLE[k] for k in keys}}
        assert SubAgentStreamUpdate(**body).dict(exclude_none=True) == body, event_type


def test_workflow_done_keeps_its_verdict_through_the_stream_endpoint():
    """THE regression, on the endpoint the runner's frames reach now. Both values matter: a
    dropped True showed a healthy run as FAILED, and a dropped False would be worse - a failed
    run reported as finished."""
    for verdict in (True, False):
        out = SubAgentStreamUpdate(
            **{"type": "workflow_done", "sessionId": "s", "workflowId": "w",
               "success": verdict, "error": "" if verdict else "boom"}
        ).dict(exclude_none=True)
        assert out["success"] is verdict, "the run's verdict must survive the round trip"
        assert "error" in out


def test_an_undeclared_field_is_never_silently_dropped():
    """The belt behind the declaration. A future producer that adds a field must not be able
    to lose it just because nobody remembered to touch this model."""
    u = WorkflowUpdate(**{"type": "workflow_done", "sessionId": "s", "aFieldFromTheFuture": 42})
    assert u.model_dump(exclude_none=True).get("aFieldFromTheFuture") == 42


def test_workflow_done_keeps_its_verdict_in_both_directions():
    """/api/workflow/update still accepts a workflow frame, and keeps its verdict."""
    for verdict in (True, False):
        out = WorkflowUpdate(
            **{"type": "workflow_done", "sessionId": "s", "workflowId": "w",
               "success": verdict, "error": "" if verdict else "boom"}
        ).model_dump(exclude_none=True)
        assert out["success"] is verdict, "the run's verdict must survive the round trip"
        assert "error" in out


def test_the_endpoints_still_serialise_through_their_models():
    """If an endpoint ever stops going through its model, this guard is measuring nothing.
    Pin the shape it relies on."""
    src = _source("vaf/harness/web_server.py")
    for route, model in (("/api/workflow/update", "WorkflowUpdate"),
                         ("/api/subagent/stream", "SubAgentStreamUpdate")):
        handler = src[src.index(f'@router.post("{route}")'):]
        handler = handler[:handler.index("\n@router.")]
        assert f"update: {model}" in handler
        assert re.search(r"update\.(dict|model_dump)\(", handler), (
            "the payload must be re-serialised from the model, which is what this guard checks"
        )


def test_a_relayed_file_record_keeps_every_field():
    """The second producer of this endpoint: `announce_file` in a sub-agent child relays the
    file's record (`parent_relay.FILE_RECORD`) for the server to write. Its fields are the
    `file_created` event's, and none may be lost on the way into the session's record."""
    from vaf.core.parent_relay import FILE_RECORD
    body = {"type": FILE_RECORD, "sessionId": "web-chat-1",
            "filePath": "/home/user/VAF_Projects/ab12cd34/web-chat-1/a.png", "title": "a.png",
            "turnId": "t1", "toolId": "call-1", "purpose": "check"}
    assert WorkflowUpdate(**body).dict(exclude_none=True) == body
