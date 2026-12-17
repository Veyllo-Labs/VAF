# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A local model server that rejects a request ends the turn as a FAILED turn.

Every other backend exit of `chat_step` goes through `_end_turn_without_answer`, which marks the
turn failed (`Agent.last_turn`). A llama-server 400 that is not about the context size (a
template rejecting a prefill, for one) returned a bare `None` instead and left `last_turn` reading
as a turn that answered. A host could not tell it from an answer, and the background run read it
as a considered "nothing to send" and kept the findings out for a day or a week.

MUTATION: put the bare `return` back on the non-200 exit -> `last_turn.failed` is False."""
import pytest
import requests

import vaf.core.thinking_mode as tm
from test_empty_retry_history import ASK, make_agent


class _Rejected:
    status_code = 400
    text = '{"error": {"message": "Assistant response prefill is incompatible with enable_thinking"}}'

    def json(self):
        return {"error": {"message": "Assistant response prefill is incompatible with enable_thinking"}}

    def iter_lines(self):
        return iter(())

    def close(self):
        pass


@pytest.fixture
def agent(monkeypatch, tmp_path):
    import vaf.core.vision_infer as vision_infer
    from vaf.harness import web_interface
    monkeypatch.setattr(vision_infer, "vision_available", lambda: False)
    monkeypatch.setattr(web_interface.get_web_interface(), "_http_fallback_push", lambda data: None)
    a = make_agent(monkeypatch, tmp_path)
    a.api_backend = None
    a.use_server = True
    monkeypatch.setattr(a, "manage_context", lambda *x, **k: None)
    calls = []

    def post(url, json=None, **kw):
        if isinstance(json, dict) and "messages" in json:
            calls.append(url)
            return _Rejected()
        raise requests.exceptions.ConnectionError("not stubbed")
    monkeypatch.setattr(requests, "post", post)
    a.server_calls = calls
    return a


def test_a_rejected_request_is_a_failed_turn(agent):
    out = agent.chat_step(user_input=ASK, raw_user_input=ASK, stream_callback=lambda c: None)
    assert agent.server_calls, "the local server lane was not taken"
    assert agent.last_turn.failed is True
    assert "HTTP 400" in (out or "")
    assert tm._turn_failed(agent) is True, "the background run would set a looked-at mark"
