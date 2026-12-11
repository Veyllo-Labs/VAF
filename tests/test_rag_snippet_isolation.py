# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""User-isolation guard for the RAG snippet / context push to the web UI.

Incident (network mode): the admin, logged in over the LAN, saw another user's ("Max") RAG
snippets in the "RAG-Snippets" hover panel. Root cause: run_memory_search_sync retrieved the
snippets correctly under the owner's scope, then pushed them to the web UI via push_update() -
an UNCONDITIONAL GLOBAL BROADCAST to every connected websocket (web_interface.py broadcast()),
with no user/session tag. A background thinking/automation run under user B's scope therefore
painted B's snippets into user A's open tab. The same held for the real_context_payload X-ray,
which carries the full prompt (incl. the "## Memory context" RAG block) + history.

Fix: route both pushes to the OWNER's connections only, fail-closed (dropped when the scope
is unknown). Both are now events on the event port stamped with the account: the snippets
through ``agent_events.announce_to_account``, the X-ray through ``publish`` with the scope, and
VAF's web listener sends each to that account's connections only
(tests/test_agent_events_web_sink.py drives that routing). These text guards fail if a future
edit reintroduces a global push_update() for either payload.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAG_PY = (ROOT / "vaf" / "memory" / "rag.py").read_text(encoding="utf-8")
AGENT_PY = (ROOT / "vaf" / "core" / "agent.py").read_text(encoding="utf-8")


def test_rag_results_push_is_user_scoped_not_global():
    """MUTATION: announce the snippets with publish(None, "rag_results", ...) and no account,
    or drop the scope gate - red."""
    # the rag_results snippet payload goes to the owner's account only, fail-closed
    assert 'announce_to_account(user_scope_id, "rag_results", {' in RAG_PY
    assert '"type": "rag_results"' not in RAG_PY, "the frame is the web listener's business"
    assert "get_web_interface" not in RAG_PY, "the engine no longer calls the web module"
    # and gated on a known scope so a missing scope drops the event instead of broadcasting
    assert "if web_sources and user_scope_id:" in RAG_PY


def _publish_calls(src: str, event_type: str) -> list:
    """Every ``agent_events.publish(self, "<event_type>", ...)`` call in ``src``."""
    import ast
    return [node for node in ast.walk(ast.parse(src))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "publish" and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant) and node.args[1].value == event_type]


def test_real_context_payload_push_is_user_scoped_not_global():
    # the X-ray (full prompt incl. memory context + history) must not be a global broadcast:
    # the engine stamps it with the turn owner's account, and the web listener sends it to
    # that account only and drops it without one (tests/test_agent_events_web_sink.py).
    calls = _publish_calls(AGENT_PY, "real_context_payload")
    assert len(calls) == 1, "the X-ray publish moved - re-point this guard"
    scope = {k.arg: k.value for k in calls[0].keywords}.get("user_scope_id")
    assert scope is not None and getattr(scope, "id", None) == "_xray_scope"
    assert '_xray_scope = getattr(self, "_current_user_scope_id", None)' in AGENT_PY


def _calls_named(src: str, name: str, event_type: str) -> list:
    """Every ``<name>(..., "<event_type>", ...)`` call in ``src``, by its type argument."""
    import ast
    out = []
    for node in ast.walk(ast.parse(src)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if called == name and any(isinstance(a, ast.Constant) and a.value == event_type
                                  for a in node.args[:2]):
            out.append(node)
    return out


def test_memory_learning_push_is_session_scoped_not_global():
    # metadata only, but a global broadcast still exposed another user's session id + "saved N
    # memories" activity to every connected client; it is an event of the chat, which the web
    # listener sends to that chat's viewers and nowhere without one. MUTATION: drop the
    # session_id keyword from either publish - red.
    assert '"type": "memory_learning"' not in RAG_PY, "the frame is the web listener's business"
    calls = _calls_named(RAG_PY, "publish", "memory_learning")
    assert len(calls) == 2, "the memory_learning publishes moved - re-point this guard"
    for call in calls:
        keywords = {k.arg: k.value for k in call.keywords}
        assert getattr(keywords.get("session_id"), "id", None) == "session_id"
        assert "user_scope_id" in keywords, "a chat event names its account explicitly"


def test_rag_results_frame_carries_no_query():
    # The query is the person's message (a credential they typed included), and the frame
    # reaches every connection of the account, other chats too; the web app reads only
    # `sources`. MUTATION: put "query": query back into the frame - red.
    import ast
    calls = _calls_named(RAG_PY, "announce_to_account", "rag_results")
    assert len(calls) == 1, "the rag_results announcement moved - re-point this guard"
    data = calls[0].args[2]
    assert isinstance(data, ast.Dict)
    assert [k.value for k in data.keys] == ["sources"]
