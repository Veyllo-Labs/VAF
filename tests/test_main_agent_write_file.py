# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""write_file as a main-agent tool (tool-friction audit, Fix 1).

The python_sandbox persistence guard redirects the model to write_file, but the
tool was excluded from the main agent (dead signpost: a perfectly formed
write_file call got "Unknown tool"). These tests pin the new contract:

- registration: write_file is no longer in MAIN_AGENT_EXCLUDED_TOOLS, but IS
  excluded in thinking mode (propose-only runs must not create files)
- execute_tool wires session workspace, session id and user scope for the call
- a relative path joins the injected chat workspace; an explicit absolute path
  is honored (home-wide policy, user decision D1=C)
- non-admin (remote) scopes are jailed to their own VAF_Projects/<uid8>
- Web-UI emits use the injected session id, never the process-global fallback
- write_file no longer trips the legacy confirmation gate (plan gate only)
- CI guard: the sandbox redirect must always point at a registered tool

Hermetic: HOME/cwd point at a pytest tmp dir (Platform.documents_dir follows
Path.home()).
"""
import re
from pathlib import Path

import pytest

import vaf.core.agent as agent_mod
from vaf.core.trust import should_gate_tool
from vaf.tools.filesystem import WriteFileTool
from vaf.tools.python_sandbox import PythonSandboxTool

AGENT_SRC = Path(agent_mod.__file__).read_text(encoding="utf-8")


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(home)
    return home


def _exclusion_literal():
    m = re.search(r"MAIN_AGENT_EXCLUDED_TOOLS = \[(.*?)\]", AGENT_SRC, re.S)
    assert m, "MAIN_AGENT_EXCLUDED_TOOLS literal not found in agent.py"
    return m.group(1)


# ── Registration ─────────────────────────────────────────────────────────────

def test_write_file_not_in_main_agent_exclusion_list():
    excluded = _exclusion_literal()
    assert '"write_file"' not in excluded
    assert '"move_file"' in excluded  # move stays sub-agent-only


def test_write_file_excluded_in_thinking_mode():
    # Whitespace-tolerant: the tuple gained schedule_reminder (reminders are
    # propose-only in thinking runs too) and then download_file; the invariant pinned
    # here is that write_file stays excluded.
    assert re.search(r'"set_timer",\s*"schedule_reminder",\s*"write_file"[,)]', AGENT_SRC), (
        "thinking-mode exclusion tuple must contain write_file - a propose-only "
        "background run must not create files"
    )


def test_execute_tool_injection_block_present():
    # Losing this branch would leave every unit test green while the workspace
    # join, emit scoping and jail silently die - guard the wiring itself.
    # Scoped to the method that owns the branch rather than to the whole file: the
    # previous version matched a hardcoded 16-space indent inside execute_tool and went
    # red purely because the block moved out to its own method at a shallower depth.
    import inspect

    import vaf.core.agent as agent_mod
    plumbing = inspect.getsource(agent_mod.Agent._chat_session_plumbing)
    m = re.search(r'if name == "write_file":(.*?)\n\s+if name in \(', plumbing, re.S)
    assert m, "write_file injection block missing from the chat session plumbing"
    block = m.group(1)
    # The WORKSPACE still comes from this branch - per-call chat-lane plumbing, not identity.
    assert 'tool_args["_session_workspace"]' in block, "injection block lost the workspace"
    # The chat (the emits) and the identity come from the tool's own declaration, which the
    # funnel honours in every lane; a name-set `_session_id` let a lane without this hook
    # pass the model's chat through (tests/test_background_anchor_owner.py).
    assert 'tool_args["_session_id"]' not in plumbing
    declared = set(getattr(WriteFileTool, "identity_kwargs", ()) or ())
    assert {"user_scope_id", "user_role", "session_id"} <= declared, (
        f"write_file lost its identity declaration: {declared}"
    )


def test_the_workspace_and_the_announced_chat_are_the_same_chat(monkeypatch, tmp_path):
    """With several main workers the agent's `current_session_id` attribute can name another
    chat than the turn's own (the contextvar). The funnel assigns `session_id` from
    `_dispatch_session_id` (contextvar first), so the workspace a relative path lands in is
    resolved from the same chat, never from the attribute. MUTATION: resolve the workspace
    from `current_session_id` again - red."""
    import contextvars

    import vaf.core.session as session_mod
    from vaf.core.subagent_ipc import set_current_session_id
    asked = []
    monkeypatch.setattr(session_mod, "resolve_agent_output_dir",
                        lambda default, session_id=None, **k: asked.append(session_id) or tmp_path)
    agent = agent_mod.Agent.__new__(agent_mod.Agent)
    agent.current_session_id = "chat-on-the-object"
    agent._current_chat_source = "web"
    agent._current_user_scope_id = "deadbeef-0000-0000-0000-000000000000"

    def turn():
        set_current_session_id("chat-of-this-turn")
        args = {"path": "a.txt", "content": "x"}
        agent._chat_session_plumbing("write_file", args)
        return agent._dispatch_session_id(), args

    funnel_chat, args = contextvars.copy_context().run(turn)
    assert funnel_chat == "chat-of-this-turn"
    assert asked == ["chat-of-this-turn"]
    assert args["_session_workspace"] == str(tmp_path)


def test_a_chat_without_a_folder_refuses_a_relative_path(monkeypatch, tmp_path):
    """Its folder is a link, so there is none to save into: a relative name is refused with the
    reason, an absolute path goes on. MUTATION: swallow the `PathEscape` in the write_file
    branch - red."""
    import vaf.core.session as session_mod
    from vaf.core.path_jail import PathEscape

    def refuse(*_a, **_k):
        raise PathEscape("This chat has no folder to save into")
    monkeypatch.setattr(session_mod, "resolve_agent_output_dir", refuse)
    agent = agent_mod.Agent.__new__(agent_mod.Agent)
    agent.current_session_id, agent._current_chat_source = "chat", "web"
    answer = agent._chat_session_plumbing("write_file", {"path": "a.txt", "content": "x"})
    assert answer == "Tool Error: This chat has no folder to save into"
    absolute = {"path": str(tmp_path / "a.txt"), "content": "x"}
    assert agent._chat_session_plumbing("write_file", absolute) is None
    assert "_session_workspace" not in absolute


# ── Workspace join (relative paths) vs explicit targets ─────────────────────

def test_relative_path_joins_injected_workspace(fake_home):
    ws = fake_home / "Documents" / "VAF_Projects" / "sess1"
    ws.mkdir(parents=True)
    out = WriteFileTool().run(path="chart.svg", content="<svg/>", _session_workspace=str(ws))
    assert "successfully" in out.lower(), out
    assert (ws / "chart.svg").read_text() == "<svg/>"


def test_relative_subpath_creates_parents_inside_workspace(fake_home):
    ws = fake_home / "Documents" / "VAF_Projects" / "sess1"
    ws.mkdir(parents=True)
    WriteFileTool().run(path="report/summary.md", content="# S", _session_workspace=str(ws))
    assert (ws / "report" / "summary.md").read_text() == "# S"


def test_explicit_absolute_path_wins_over_workspace(fake_home):
    # Home-wide policy (user decision D1=C): an explicit absolute target is honored.
    ws = fake_home / "Documents" / "VAF_Projects" / "sess1"
    ws.mkdir(parents=True)
    (fake_home / "Documents").mkdir(exist_ok=True)
    target = fake_home / "Documents" / "explicit.txt"
    WriteFileTool().run(path=str(target), content="x", _session_workspace=str(ws))
    assert target.read_text() == "x"
    assert not (ws / "explicit.txt").exists()


def test_unscoped_call_keeps_legacy_reroute(fake_home):
    # Direct consumers (coder/engine/librarian) pass no injected kwargs - the
    # home-reroute guard must behave exactly as pinned in test_write_file_reroute.py.
    WriteFileTool().run(path="bare_draft", content="x")
    assert not (fake_home / "bare_draft").exists()
    assert (fake_home / "Documents" / "VAF" / "bare_draft").read_text() == "x"


# ── Per-user jail (remote/non-admin sessions) ────────────────────────────────

def test_jail_blocks_foreign_user_projects(fake_home):
    foreign = fake_home / "Documents" / "VAF_Projects" / "cafe1234" / "x.txt"
    out = WriteFileTool().run(
        path=str(foreign), content="x",
        user_scope_id="deadbeef-0000-0000-0000-000000000000",
    )
    assert "outside your own data" in out.lower(), out
    assert not foreign.exists()


def test_jail_allows_own_user_root(fake_home):
    own = fake_home / "Documents" / "VAF_Projects" / "deadbeef" / "chat1" / "ok.txt"
    out = WriteFileTool().run(
        path=str(own), content="x",
        user_scope_id="deadbeef-0000-0000-0000-000000000000",
    )
    assert "successfully" in out.lower(), out
    assert own.read_text() == "x"


def test_jail_blocks_home_paths_outside_projects(fake_home):
    # A remote user's allowed roots are ONLY their own VAF_Projects/<uid8> -
    # personal folders stay off-limits (fail-closed, librarian precedent).
    (fake_home / "Documents").mkdir(exist_ok=True)
    target = fake_home / "Documents" / "private.txt"
    out = WriteFileTool().run(
        path=str(target), content="x",
        user_scope_id="deadbeef-0000-0000-0000-000000000000",
    )
    assert "outside your own data" in out.lower(), out
    assert not target.exists()


def test_admin_scope_none_is_not_jailed(fake_home):
    # Local admin (user_scope_id None): home-wide access per D1=C.
    (fake_home / "Documents").mkdir(exist_ok=True)
    target = fake_home / "Documents" / "admin.txt"
    out = WriteFileTool().run(path=str(target), content="x", user_scope_id=None)
    assert target.read_text() == "x"


def test_local_admin_scope_uuid_is_not_jailed(fake_home, monkeypatch):
    # Live regression: the logged-in OWNER session
    # carries the admin's real UUID, not None - it must not be jailed out of the
    # VAF_Projects root (librarian _compute_jail semantics: no scope OR the
    # local-admin scope = admin).
    import vaf.core.config as config_mod
    admin_uuid = "ab12cd34-0000-4000-8000-000000000001"
    monkeypatch.setattr(config_mod, "get_local_admin_scope_id", lambda: admin_uuid)
    target = fake_home / "Documents" / "VAF_Projects" / "flat_root.py"
    out = WriteFileTool().run(path=str(target), content="print(1)", user_scope_id=admin_uuid)
    assert "successfully" in out.lower(), out
    assert target.read_text() == "print(1)"


def test_non_admin_scope_still_jailed(fake_home, monkeypatch):
    import vaf.core.config as config_mod
    monkeypatch.setattr(config_mod, "get_local_admin_scope_id",
                        lambda: "ab12cd34-0000-4000-8000-000000000001")
    target = fake_home / "Documents" / "VAF_Projects" / "flat_root.py"
    out = WriteFileTool().run(path=str(target), content="x",
                              user_scope_id="deadbeef-0000-0000-0000-000000000000")
    assert "outside your own data" in out.lower(), out
    assert not target.exists()


# ── Binary lane (content_base64) ─────────────────────────────────────────────

def test_base64_binary_roundtrip(fake_home):
    import base64
    png_magic = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    ws = fake_home / "Documents" / "VAF_Projects" / "sess1"
    ws.mkdir(parents=True)
    out = WriteFileTool().run(path="diagram.png",
                              content_base64=base64.b64encode(png_magic).decode(),
                              _session_workspace=str(ws))
    assert "successfully" in out.lower(), out
    assert (ws / "diagram.png").read_bytes() == png_magic


def test_base64_invalid_is_tool_error(fake_home):
    out = WriteFileTool().run(path="x.png", content_base64="not!!valid@@base64")
    assert out.startswith("Tool Error:"), out


def test_base64_and_content_together_rejected(fake_home):
    out = WriteFileTool().run(path="x.png", content="text", content_base64="aGk=")
    assert out.startswith("Tool Error:"), out


def test_neither_content_nor_base64_rejected(fake_home):
    out = WriteFileTool().run(path="x.txt")
    assert out.startswith("Tool Error:"), out


def test_explicit_empty_content_still_writes_empty_file(fake_home):
    ws = fake_home / "Documents" / "VAF_Projects" / "sess1"
    ws.mkdir(parents=True)
    out = WriteFileTool().run(path="empty.txt", content="", _session_workspace=str(ws))
    assert "successfully" in out.lower(), out
    assert (ws / "empty.txt").read_bytes() == b""


def test_write_outside_workspace_carries_ui_visibility_note(fake_home):
    # Live case: the deliverable was copied to the VAF_Projects ROOT,
    # invisible to the UI file browser / LAN clients. Absolute writes outside the
    # injected workspace stay ALLOWED (admin freedom) but must say so.
    ws = fake_home / "Documents" / "VAF_Projects" / "sess1"
    ws.mkdir(parents=True)
    outside = fake_home / "Documents" / "VAF_Projects" / "root_level.png"
    out = WriteFileTool().run(path=str(outside), content="x", _session_workspace=str(ws))
    assert "successfully" in out.lower(), out
    assert "OUTSIDE the chat workspace" in out, out


def test_write_inside_workspace_has_no_note(fake_home):
    ws = fake_home / "Documents" / "VAF_Projects" / "sess1"
    ws.mkdir(parents=True)
    out = WriteFileTool().run(path="inside.txt", content="x", _session_workspace=str(ws))
    assert "OUTSIDE the chat workspace" not in out, out


def test_unscoped_writes_have_no_note(fake_home):
    # Direct consumers (coder/engine) inject no workspace - no note, byte-identical output.
    (fake_home / "Documents").mkdir(exist_ok=True)
    out = WriteFileTool().run(path=str(fake_home / "Documents" / "plain.txt"), content="x")
    assert "OUTSIDE the chat workspace" not in out, out


def test_sandbox_redirect_mentions_binary_lane():
    msg = PythonSandboxTool._blocked_persistence_write(
        "plt.savefig('/home/u/Documents/chart.png')"
    )
    assert msg and "export_files" in msg, (
        "sandbox redirect must document the binary lane (relative path + export_files)"
    )


# ── Emit-site session scoping ────────────────────────────────────────────────

def test_emits_use_the_declared_session_id(fake_home, monkeypatch):
    captured = {}
    import vaf.core.agent_events as events
    monkeypatch.setattr(events, "announce_file",
                        lambda sid, path, title=None: captured.setdefault("file_sid", sid))
    monkeypatch.setattr(events, "announce_document",
                        lambda sid, path, title=None: captured.setdefault("doc_sid", sid))
    monkeypatch.setenv("VAF_SESSION_ID", "env-session")
    ws = fake_home / "Documents" / "VAF_Projects" / "sess1"
    ws.mkdir(parents=True)
    WriteFileTool().run(path="note.txt", content="x",
                        _session_workspace=str(ws), session_id="injected-session")
    assert captured.get("file_sid") == "injected-session"
    assert captured.get("doc_sid") == "injected-session"


# ── Gates ────────────────────────────────────────────────────────────────────

def test_write_file_no_longer_trips_legacy_confirmation_gate():
    assert should_gate_tool("write_file") is False
    assert should_gate_tool("move_file") is True


# ── CI guard: no dead signposts ──────────────────────────────────────────────

def test_sandbox_redirect_points_at_registered_tool():
    msg = PythonSandboxTool._blocked_persistence_write(
        "open('/home/u/Documents/out.txt', 'w').write('hi')"
    )
    assert msg and "write_file" in msg, "sandbox persistence guard changed shape"
    # Every tool the redirect tells the model to call must exist for the main
    # agent - a redirect to an excluded tool is the dead-signpost bug class.
    # Tool references appear as `name(path=...` call examples in the message.
    referenced = set(re.findall(r"\b(\w+)\(path=", msg))
    assert referenced, "redirect no longer names a concrete tool call"
    excluded = _exclusion_literal()
    for tool in referenced:
        assert f'"{tool}"' not in excluded, (
            f"python_sandbox redirect points at '{tool}', which is excluded "
            f"from the main agent (dead signpost)"
        )
