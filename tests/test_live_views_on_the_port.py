# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The live views of VAF's sub-agents and browsers are events on the agent event port.

`progress.StatePublisher` (the coder, research, document, librarian and learning views), the
browser agent's screenshot loop and the interactive browser hand their frames to
`agent_events.publish`; every listener hears them, and VAF's web listener sends or relays
them (tests/test_agent_events_web_sink.py). The web interface's emitters, its private relay
and the hand-built copies of the server's address are gone; the address has one source,
`vaf.core.parent_relay.internal_api_base`.
"""
import ast
import asyncio
import json
import queue
import re
from pathlib import Path

import pytest

from vaf.core import agent_events
from vaf.core.platform import Platform

ROOT = Path(__file__).resolve().parents[1]
SESSION = "green123456"
SCOPE = "ab12cd34-0000-4000-8000-00000000000a"

# The web module's members this move deleted: the relay and its predicate, the transport
# fork, the primitive and its nine wrappers.
_GONE = ("_BRIDGE_POOL", "_post_to_parent", "_in_subagent_subprocess", "_bridge_or_push",
         "emit_agent_state", "emit_browser_frame", "emit_browser_step", "emit_browser_state",
         "emit_browser_interactive_state", "emit_learn_state", "emit_coder_code",
         "emit_research_state", "emit_document_state", "emit_librarian_state",
         "emit_coder_state")
# Not even named in text (a docstring that names it describes a mechanism that is gone).
_UNNAMED = ("_post_to_parent", "_BRIDGE_POOL", "_bridge_or_push", "_in_subagent_subprocess",
            "emit_agent_state")


@pytest.fixture(autouse=True)
def _only_our_listeners(monkeypatch):
    monkeypatch.setattr(agent_events, "_listeners", ())


def _hear():
    heard = []
    agent_events.add_event_listener(heard.append)
    return heard


def _vaf_files():
    return sorted((ROOT / "vaf").rglob("*.py"))


# ── the web members are gone ────────────────────────────────────────────────────

def test_the_web_members_are_gone():
    """MUTATION: keep emit_agent_state as an alias on the manager - red."""
    import vaf.harness.web_interface as web_interface
    left = [n for n in _GONE if hasattr(web_interface, n)
            or hasattr(web_interface.WebInterfaceManager, n)]
    assert left == []
    named, called = [], []
    for path in _vaf_files():
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        named += [f"{rel}: {n}" for n in _UNNAMED if re.search(rf"\b{n}\b", text)]
        for node in ast.walk(ast.parse(text)):
            name = (node.attr if isinstance(node, ast.Attribute)
                    else node.id if isinstance(node, ast.Name)
                    else node.name if isinstance(node, (ast.FunctionDef, ast.alias))
                    else None)
            if name in _GONE:
                called.append(f"{rel}:{getattr(node, 'lineno', 0)} {name}")
    assert named == []
    assert called == []


_ADDRESS = re.compile(r"8005\s+if\b|127\.0\.0\.1:\{[^}]*\}/api/")
# A command printed for the person to type (the public LAN port), not a call of the program.
_ADDRESS_ALLOWED = {"vaf/cli/cmd/users.py": 1}


def test_one_source_for_the_address():
    """Only the relay computes where the local server listens.
    MUTATION: restore research_agent's `port = 8005 if tls_on else 8001` - red."""
    found = {}
    for path in _vaf_files():
        rel = path.relative_to(ROOT).as_posix()
        if rel == "vaf/core/parent_relay.py":
            continue
        hits = len(_ADDRESS.findall(path.read_text(encoding="utf-8")))
        if hits:
            found[rel] = hits
    assert found == _ADDRESS_ALLOWED


@pytest.mark.parametrize("rel", ["vaf/core/subagent_ipc.py", "vaf/core/progress.py",
                                 "vaf/core/browser_interactive.py",
                                 "vaf/tools/browser_agent.py"])
def test_the_producers_do_not_import_the_web_module(rel):
    """MUTATION: bring back the get_web_interface import in browser_interactive._emit -
    red."""
    tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
    imports = [node.lineno for node in ast.walk(tree)
               if (isinstance(node, ast.ImportFrom) and node.module == "vaf.harness.web_interface")
               or (isinstance(node, ast.Import)
                   and any(a.name == "vaf.harness.web_interface" for a in node.names))]
    assert imports == []


# ── the producers publish ───────────────────────────────────────────────────────

def test_state_publisher_publishes_on_the_port():
    """One event of the publisher's type, the state as its data, the given chat, True.
    MUTATION: call emit instead of publish (the sink's lane) - red."""
    from vaf.core.progress import StatePublisher
    heard = _hear()
    state = {"fileTree": [{"name": "a.py", "status": "W"}], "taskProgress": "Task 1/3"}
    assert StatePublisher("coder_state").publish(state, session_id=SESSION) is True
    [event] = heard
    assert (event.type, event.data, event.session_id) == ("coder_state", state, SESSION)
    assert event.user_scope_id is None, "no producer, no account"


class _Browser:
    """One tick of a browser-use session: a screenshot and the page's address. The stop
    event is set by the screenshot, so the loop ends after this tick."""

    def __init__(self, stop):
        self.stop = stop

    async def take_screenshot(self, **_kw):
        self.stop.set()
        return b"\xff\xd8jpeg"

    async def get_current_page_url(self):
        return "https://example.org/"


def test_browser_loop_publishes_three_types(monkeypatch):
    """A step line, a frame (frame, url, timestamp, in that order) and the dock state.
    MUTATION: drop timestamp from the frame - red."""
    from vaf.tools.browser_agent import BrowserAgentTool
    monkeypatch.setattr(BrowserAgentTool, "_build_browser_state",
                        staticmethod(lambda agent, task, url, max_steps: {
                            "task": task, "url": url, "maxSteps": max_steps}))
    heard = _hear()
    log_queue = queue.Queue()
    log_queue.put("Step 1: navigate")

    async def one_tick():
        stop = asyncio.Event()
        await BrowserAgentTool._screenshot_loop(_Browser(stop), SESSION, stop, log_queue,
                                                agent=object(), task="find it", max_steps=5)

    asyncio.run(one_tick())
    assert [e.type for e in heard] == ["browser_step_update", "browser_frame_update",
                                       "browser_state"]
    assert all(e.session_id == SESSION for e in heard)
    step, frame, state = (e.data for e in heard)
    assert step == {"line": "Step 1: navigate"}
    assert list(frame) == ["frame", "url", "timestamp"]
    assert (frame["frame"], frame["url"]) == ("/9hqcGVn", "https://example.org/")
    assert state == {"task": "find it", "url": "https://example.org/", "maxSteps": 5}


def test_interactive_state_published():
    """The lease status of the hand-driven browser window, as given, for its chat.
    MUTATION: publish it under browser_state - red."""
    from vaf.core.browser_interactive import InteractiveBrowserManager
    heard = _hear()
    payload = {"status": "active", "reason": "", "saving": False, "streamPath": "/s/t/",
               "viewerConnected": True}
    InteractiveBrowserManager._emit(None, payload, SESSION)
    [event] = heard
    assert (event.type, event.data, event.session_id) == (
        "browser_interactive_state", payload, SESSION)


# ── inside a tool call, the producing agent hears it ────────────────────────────

@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Platform, "vaf_dir", staticmethod(lambda: tmp_path / "vaf"))
    import vaf.core.log_helper as log_helper
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(log_helper, "get_app_log_dir", lambda: tmp_path / "logs")
    return tmp_path


class _ViewTool:
    """Feeds a live view, as the librarian does inside its tool call."""
    name = "zz_view_probe"
    description = "feeds a live view"
    parameters = {"type": "object", "properties": {}}
    secret_args = ()
    permission_level = "safe"
    admin_only = False
    channel_restrictions = ()
    identity_kwargs = ()

    def run(self, **kwargs):
        from vaf.core.progress import StatePublisher
        StatePublisher("librarian_state").publish({"stage": "scanning"}, session_id=SESSION)
        return "fed"


def test_a_live_view_in_a_tool_call_reaches_the_agent(isolated):
    """The agent's own listener hears the view of its tool call, with its account, and so
    does the process. MUTATION: publish under producing(None) in StatePublisher - red."""
    from vaf.core.agent import Agent
    agent = Agent(register_signals=False, run_kind="chat",
                  config_overrides={"provider": "openai", "api_key_openai": "sk-test"})
    agent.init_chat()
    agent._active_tools = None
    agent.tools["zz_view_probe"] = _ViewTool()
    agent._current_user_scope_id = SCOPE
    mine, process = [], _hear()
    agent.add_event_listener(mine.append)
    assert agent.execute_tool("zz_view_probe", {}) == "fed"
    views = [e for e in mine if e.type == "librarian_state"]
    assert [(e.data, e.session_id, e.user_scope_id) for e in views] == [
        ({"stage": "scanning"}, SESSION, SCOPE)]
    assert [e for e in process if e.type == "librarian_state"] == views
    assert json.loads(json.dumps(views[0].data)) == {"stage": "scanning"}


def test_the_internal_routes_are_posted_only_through_the_relay():
    """/api/subagent/stream and /api/workflow/update are reached only through
    vaf.core.parent_relay (post, send, relay), which skips environment proxies: no file under
    vaf/ builds their URL itself for an HTTP call. MUTATION: restore the workflow command's
    requests.post(f"{internal_api_base()}/api/workflow/update", ...) - red."""
    routes = ("/api/subagent/stream", "/api/workflow/update")
    offenders = []
    for path in _vaf_files():
        rel = path.relative_to(ROOT).as_posix()
        if rel == "vaf/core/parent_relay.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and node.args
                    and isinstance(node.args[0], ast.JoinedStr)):
                continue
            parts = [v.value for v in node.args[0].values if isinstance(v, ast.Constant)]
            if any(route in str(part) for part in parts for route in routes):
                offenders.append(f"{rel}:{node.lineno}")
    assert offenders == []
