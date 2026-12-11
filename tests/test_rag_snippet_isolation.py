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

Fix: route both pushes to the OWNER's connections only via push_update_to_user(scope, ...),
which is fail-closed (drops the event when the scope is unknown). These text guards fail if a
future edit reintroduces a global push_update() for either payload.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAG_PY = (ROOT / "vaf" / "memory" / "rag.py").read_text(encoding="utf-8")
AGENT_PY = (ROOT / "vaf" / "core" / "agent.py").read_text(encoding="utf-8")


def _push_call_before(src: str, marker: str) -> str:
    """Return the nearest get_web_interface().<call> that precedes `marker`."""
    idx = src.index(marker)
    calls = list(re.finditer(r"get_web_interface\(\)\.(\w+)\(", src[:idx]))
    assert calls, f"no web_interface push call found before {marker!r}"
    return calls[-1].group(1)


def test_rag_results_push_is_user_scoped_not_global():
    # the rag_results snippet payload must be pushed to the owner only, fail-closed
    assert '"type": "rag_results"' in RAG_PY
    assert _push_call_before(RAG_PY, '"type": "rag_results"') == "push_update_to_user"
    assert "push_update_to_user(user_scope_id, {" in RAG_PY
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


def test_memory_learning_push_is_session_scoped_not_global():
    # metadata only, but a global broadcast still exposed another user's session id + "saved N
    # memories" activity to every connected client; route it per session instead.
    markers = list(re.finditer(r'"type": "memory_learning"', RAG_PY))
    assert markers, "memory_learning push not found"
    for m in markers:
        calls = list(re.finditer(r"get_web_interface\(\)\.(\w+)\(", RAG_PY[: m.start()]))
        assert calls and calls[-1].group(1) == "_push_session_update", (
            "memory_learning must be pushed via _push_session_update, not a global push_update"
        )


def test_rag_results_frame_carries_no_query():
    # The query is the person's message (a credential they typed included), and the frame
    # reaches every connection of the account, other chats too; the web app reads only
    # `sources`. MUTATION: put "query": query back into the frame - red.
    import ast
    frames = [node for node in ast.walk(ast.parse(RAG_PY)) if isinstance(node, ast.Dict)
              and any(isinstance(k, ast.Constant) and k.value == "type"
                      and isinstance(v, ast.Constant) and v.value == "rag_results"
                      for k, v in zip(node.keys, node.values))]
    assert len(frames) == 1, "the rag_results frame moved - re-point this guard"
    assert [k.value for k in frames[0].keys] == ["type", "sources"]
