# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The coder gives a tool call back the way the provider sent it.

It talks to Gemini over Google's OpenAI-compatible endpoint, which puts the thought signature
of a call beside the OpenAI fields and, from Gemini 3 on, refuses the next request without it.
The coder rebuilt each call from the fields it knows. The field name used here is invented on
purpose: whatever stands there goes back.
"""
import json

import pytest

from test_coder_connection_loss import PLAN, _call, _delta, _sse, _Stop, rig  # noqa: F401

GOOGLE = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
EXTRA = {"vendor": {"signature": "-__-APv_\u00e4==", "n": [1, None]}}


@pytest.fixture
def google(rig, monkeypatch):  # noqa: F811
    from vaf.core.config import Config
    rig.url = GOOGLE
    monkeypatch.setenv("VAF_PROVIDER", "google")
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, d=None, _g=Config.get: "gemini-3.8-flash" if k == "api_model_google"
        else _g(k, d)))
    return rig


def _calls(request):
    return [c for m in request["messages"] for c in (m.get("tool_calls") or [])]


def test_an_unknown_key_of_a_call_goes_back_unchanged(google):
    """MUTATION: rebuild the call from its named fields only; or copy the key to the call
    after it."""
    first = _call("c2", "read_file", path="index.html")
    first["choices"][0]["delta"]["tool_calls"][0]["surprise"] = EXTRA
    # The rest of a call arrives without the key, or with a null: neither takes it away.
    rest = _delta(tool_calls=[{"index": 0, "surprise": None, "function": {"arguments": ""}}])
    second = _call("c3", "list_files", path=".")
    with pytest.raises(_Stop):
        google.run(PLAN, _sse(first, rest), _sse(second))
    assert google.requests[0]["model"] == "gemini-3.8-flash"
    for request in google.requests[2:4]:
        calls = {c["id"]: c for c in _calls(request)}
        assert calls["c2"]["surprise"] == EXTRA
        assert json.loads(calls["c2"]["function"]["arguments"]) == {"path": "index.html"}
    assert set(calls["c3"]) == {"id", "type", "function"}


def test_two_calls_of_one_answer_keep_their_own_key(google):
    """MUTATION: start a new call with the unknown keys of the one before it."""
    one = _call("c2", "read_file", path="index.html")
    two = _call("c3", "list_files", path=".")
    one["choices"][0]["delta"]["tool_calls"][0]["surprise"] = EXTRA
    two["choices"][0]["delta"]["tool_calls"][0]["index"] = 1
    with pytest.raises(_Stop):
        google.run(PLAN, _sse(one, two))
    calls = {c["id"]: c for c in _calls(google.requests[2])}
    assert calls["c2"]["surprise"] == EXTRA and "surprise" not in calls["c3"]


def test_claude_opus_4_8_is_asked_without_a_temperature(rig, monkeypatch):  # noqa: F811
    """MUTATION: drop the anthropic condition in openai_request_params."""
    from vaf.core.config import Config
    rig.url = "https://api.anthropic.com/v1/chat/completions"
    monkeypatch.setenv("VAF_PROVIDER", "anthropic")
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, k, d=None, _g=Config.get: "claude-opus-4-8" if k == "api_model_anthropic"
        else _g(k, d)))
    with pytest.raises(_Stop):
        rig.run(_sse(_call("c1", "read_file", path="index.html")))
    assert rig.requests and all(r["model"] == "claude-opus-4-8" for r in rig.requests)
    assert not any("temperature" in r for r in rig.requests)
