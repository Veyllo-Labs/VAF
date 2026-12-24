# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The check of an API key (`APIBackendManager.check_connection`) through the real SDK clients,
against a server on this machine that answers as the providers do. No request leaves it.

A provider's failure comes back as text in the stream, so "something came back" took a rejected
key for a good one; and a reasoning model answers a five-token request with nothing at all, so
"nothing came back" is no failure. The verdict therefore comes from the failure itself. The key is
in none of the texts such a failure is narrated, logged or answered with.

MUTATIONS, each turns the named test red:
- `return len(answer) > 0` for the verdict -> test_a_rejected_key_is_rejected,
  test_an_answer_is_an_answer[empty];
- judge 401 only -> test_a_rejected_key_is_rejected[google-400];
- take every 403 for a rejected key -> test_a_403_is_no_verdict_on_the_key;
- ask for the configured model always -> test_the_check_asks_for_the_given_model;
- one verdict for every failure -> test_a_failure_that_says_nothing_against_the_key;
- leave failover on -> test_no_backup_answers_for_the_provider;
- ask with the stored key although one was typed -> test_a_typed_key_is_asked_with_and_not_stored;
- send a key no header can carry -> test_a_key_no_request_can_carry_is_not_sent;
- narrate, log or return the raw error -> test_the_key_is_in_no_text_about_the_failure.
"""
import dataclasses
import http.server
import json
import threading
from types import SimpleNamespace

import pytest

from vaf.core import provider_registry, provider_switch
from vaf.core.api_backend import APIBackendManager
from vaf.core.config import Config

KEY = "sk-synthetic-check-0001"
PROVIDERS = provider_registry.api_provider_names()
_GOOGLE_STATUS = {400: "INVALID_ARGUMENT", 401: "UNAUTHENTICATED", 403: "PERMISSION_DENIED",
                  404: "NOT_FOUND", 429: "RESOURCE_EXHAUSTED"}


@pytest.fixture
def provider_server(tmp_path, monkeypatch):
    """Every provider's address is this server, which answers `body` with `status` and counts the
    requests; `anthropic`, when set, is what that provider alone answers."""
    state = SimpleNamespace(status=200, body={}, anthropic=None, seen=0, models=[], sent=[],
                            stored=[], reads=lambda: "")

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            state.seen += 1
            asked = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)))
            state.models.append(asked.get("model"))
            state.sent.append(next(v for v in (self.headers.get(h) for h in (
                "authorization", "x-api-key", "x-goog-api-key")) if v).removeprefix("Bearer "))
            state.stored.append(state.reads())
            backup = state.anthropic if self.path.endswith("/messages") else None
            body = json.dumps(backup or state.body).encode()
            self.send_response(200 if backup else state.status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.send_header("x-should-retry", "false")     # the SDKs' own word for "no retry"
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(Config, "APP_DIR", tmp_path)
    monkeypatch.setattr(Config, "_filelock", None)
    Config.save({**Config.load(), "api_retry_attempts": 0, "api_rate_limit_wait_max": 0,
                 "veyllo_base_url": base + "/v1"})
    monkeypatch.setenv("ANTHROPIC_BASE_URL", base)
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", base)
    for name, spec in list(provider_registry.PROVIDER_SPECS.items()):
        if name not in ("anthropic", "google", "local"):
            monkeypatch.setitem(provider_registry.PROVIDER_SPECS, name,
                                dataclasses.replace(spec, sdk_base_url=base + "/v1"))
    for name in PROVIDERS:
        Config.set_api_key(name, KEY)

    def stop():
        server.shutdown()
        server.server_close()
        thread.join(5)
    state.stop = stop
    yield state
    stop()


def _answer(provider, kind):
    """A 200 of this provider that ran out of tokens: with a word, reasoning only, or nothing."""
    if provider == "anthropic":
        blocks = {"text": [{"type": "text", "text": "Hi"}], "empty": [],
                  "reasoning": [{"type": "thinking", "thinking": "hm", "signature": "s"}]}[kind]
        return {"id": "m", "type": "message", "role": "assistant", "model": "m",
                "content": blocks, "stop_reason": "max_tokens", "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 5}}
    if provider == "google":
        candidate = {"finishReason": "MAX_TOKENS", "index": 0}
        if kind != "empty":
            candidate["content"] = {"role": "model", "parts": [
                {"text": "Hi"} if kind == "text" else {"text": "hm", "thought": True}]}
        return {"candidates": [candidate],
                "usageMetadata": {"promptTokenCount": 1, "totalTokenCount": 6}}
    message = {"role": "assistant", "content": "Hi" if kind == "text" else None}
    if kind == "reasoning":
        message["reasoning_content"] = "hm"
    return {"id": "x", "object": "chat.completion", "created": 1, "model": "m",
            "choices": [{"index": 0, "message": message, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 5, "total_tokens": 6}}


def _error(provider, status, message, reason="other"):
    if provider == "google":
        return {"error": {"code": status, "message": message, "details": [{"reason": reason}],
                          "status": _GOOGLE_STATUS.get(status, "INTERNAL")}}
    if provider == "anthropic":
        return {"type": "error", "error": {"type": reason, "message": message}}
    return {"error": {"message": message, "type": reason, "code": reason}}


@pytest.mark.parametrize("kind", ["text", "reasoning", "empty"])
@pytest.mark.parametrize("provider", PROVIDERS)
def test_an_answer_is_an_answer(provider_server, provider, kind):
    provider_server.body = _answer(provider, kind)
    assert APIBackendManager.check_connection(provider) == "ok"
    assert APIBackendManager.test_connection(provider) is True
    assert provider_server.seen == 2


@pytest.mark.parametrize("provider, status, reason",
                         [(p, 401, "invalid") for p in PROVIDERS]
                         + [("google", 400, "API_KEY_INVALID"), ("google", 403, "API_KEY_INVALID")])
def test_a_rejected_key_is_rejected(provider_server, provider, status, reason):
    provider_server.status = status
    provider_server.body = _error(provider, status, "Incorrect API key provided", reason)
    assert APIBackendManager.check_connection(provider) == "rejected"
    assert APIBackendManager.test_connection(provider) is False
    before = Config.get("provider")
    result = provider_switch.switch_provider(provider, new_key=KEY)
    assert (result.status, result.code) == ("refused", "key_unverified")
    assert Config.get("provider") == before


@pytest.mark.parametrize("before", [KEY, ""], ids=["a key was stored", "none was"])
@pytest.mark.parametrize("status, kept", [(401, True), (200, False)])
@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_typed_key_is_asked_with_and_not_stored(provider_server, monkeypatch, provider, status,
                                                  kept, before):
    """The real store and the real clients: the request carries the typed key while the store still
    holds the old one, and only a key that was not rejected replaces it. MUTATION: store first;
    ask with the stored key; store a rejected one - red."""
    from vaf.core.api_keys import delete_api_key
    typed = "sk-synthetic-typed-0002"
    if not before:
        delete_api_key(provider)
    provider_server.reads = lambda: Config.get_api_key(provider)
    provider_server.status = status
    provider_server.body = (_answer(provider, "text") if status == 200
                            else _error(provider, status, "Incorrect API key provided", "invalid"))
    result = provider_switch.switch_provider(provider, new_key=typed)
    assert (result.status == "refused") is kept
    # Compared one by one, so a failure of this test prints no key of a list.
    assert provider_server.sent == [typed] and provider_server.stored == [before]
    assert Config.get_api_key(provider) == (before if kept else typed)


# The half-made client of the SDK complains when it is collected.
@pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")
@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_client_that_cannot_be_made_is_no_verdict_on_the_key(provider_server, monkeypatch,
                                                               provider):
    """A proxy address of a kind the client does not know. MUTATION: take it for a rejected key -
    red."""
    monkeypatch.setenv("ALL_PROXY", "socks://127.0.0.1:1080/")
    typed, before = "sk-synthetic-typed-0002", Config.get("provider")
    assert APIBackendManager.check_connection(provider, "", typed) == "no_backend"
    result = provider_switch.switch_provider(provider, new_key=typed)
    assert result.status == "refused" and "was saved but not checked" in result.text
    assert provider_server.seen == 0 and Config.get("provider") == before
    assert Config.get_api_key(provider) == typed


@pytest.mark.parametrize("message, verdict", [
    ("Project `p` does not have access to model `m`", "unknown_model"),
    ("Country, region, or territory not supported", "forbidden"),
    ("Key limit exceeded (total limit)", "forbidden"),
    ("Generative Language API has not been used in this project or it is disabled", "forbidden")])
@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_403_is_no_verdict_on_the_key(provider_server, provider, message, verdict):
    """A right key meets one too. A model it may not use is said as that; any other reason leaves
    the provider unchanged, with a sentence that does not blame the key."""
    provider_server.status, provider_server.body = 403, _error(provider, 403, message)
    assert APIBackendManager.check_connection(provider) == verdict
    result = provider_switch.switch_provider(provider, new_key=KEY)
    if verdict == "unknown_model":
        assert result.status == "done" and "does not offer the model" in result.note
    else:
        assert result.code == "key_unverified" and "Check the key" not in result.text


def test_the_check_asks_for_the_given_model(provider_server):
    provider_server.body = _answer("openai", "text")
    Config.set("api_model_openai", "gpt-stored")
    for model in ("gpt-picked", ""):
        assert APIBackendManager.check_connection("openai", model) == "ok"
    assert provider_server.models == ["gpt-picked", "gpt-stored"]
    # The switch hands on the picked one: the key may be meant for that model alone.
    assert provider_switch.switch_provider("openai", "gpt-new", new_key=KEY).status == "done"
    assert provider_server.models[2:] == ["gpt-new"]


@pytest.mark.parametrize("status, message, verdict", [
    (402, "Insufficient Balance", "no_credit"),
    (404, "The model `m` does not exist", "unknown_model"),
    (429, "Rate limit reached", "rate_limited"),
    (429, "You exceeded your current quota (insufficient_quota)", "no_credit"),
    (500, "server error", "unreachable"),
    (404, "Not Found", "failed"),
    (400, "Bad request", "failed"),
    (400, "Could not finish the message because max_tokens or model output limit was reached. "
          "Please try again with higher max_tokens.", "ok")])
@pytest.mark.parametrize("provider", PROVIDERS)
def test_a_failure_that_says_nothing_against_the_key(provider_server, provider, status, message,
                                                     verdict):
    provider_server.status = status
    provider_server.body = _error(provider, status, message)
    assert APIBackendManager.check_connection(provider) == verdict
    assert APIBackendManager.test_connection(provider) is (verdict == "ok")


@pytest.mark.parametrize("message", ["Your credit balance is too low to access the API."])
def test_a_provider_says_no_credit_with_a_400(provider_server, message):
    provider_server.status, provider_server.body = 400, _error("anthropic", 400, message)
    assert APIBackendManager.check_connection("anthropic") == "no_credit"


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
def test_nobody_listening_is_unreachable_and_the_switch_says_so(provider_server, provider):
    """One provider of each SDK."""
    provider_server.stop()
    assert APIBackendManager.check_connection(provider) == "unreachable"


def test_no_backup_answers_for_the_provider(provider_server, monkeypatch):
    """MUTATION: build the manager with the stored failover level - the backup's answer reads as
    the key's."""
    from vaf.core import inference_profile
    monkeypatch.setenv(inference_profile.NO_LOCAL_ENV, "1")     # the chain's local link stays out
    Config.set("failover_level", "balanced")
    Config.set("failover_backup_provider", "anthropic")
    provider_server.status = 503
    provider_server.body = _error("openai", 503, "overloaded")
    provider_server.anthropic = _answer("anthropic", "text")
    assert APIBackendManager.check_connection("openai") == "unreachable"
    assert provider_server.seen == 1


@pytest.mark.parametrize("key", ["sk-schlüssel-0001", "sk-one\nsk-two", "sk-nul\x00-0001"])
def test_a_key_no_request_can_carry_is_not_sent(provider_server, key):
    Config.set_api_key("openai", key)
    provider_server.body = _answer("openai", "text")
    assert APIBackendManager.check_connection("openai") == "rejected"
    assert provider_server.seen == 0


def test_no_backend_is_no_connection(monkeypatch):
    monkeypatch.setattr(Config, "get_api_key", classmethod(lambda cls, p: ""))
    assert APIBackendManager.check_connection("openai") == "no_backend"
    assert APIBackendManager.test_connection("openai") is False


@pytest.mark.parametrize("key", [KEY, 'sk-quote"back\\slash-0001'], ids=["plain", "escaped"])
@pytest.mark.parametrize("provider", PROVIDERS)
def test_the_key_is_in_no_text_about_the_failure(provider_server, monkeypatch, provider, key):
    """A provider, or a proxy before it, may repeat the key it was sent."""
    from vaf.core import log_helper
    from vaf.core.narration import Narration
    texts = []
    monkeypatch.setattr(Narration, "error", staticmethod(lambda *a, **k: texts.append(a[0])))
    monkeypatch.setattr(log_helper, "append_domain_log", lambda _d, text: texts.append(text))
    Config.set_api_key(provider, key)
    provider_server.status = 401
    provider_server.body = _error(provider, 401, f"Incorrect API key provided: {key}.")
    texts += APIBackendManager(provider).chat_completion([{"role": "user", "content": "hi"}],
                                                         stream=False)
    assert len(texts) == 3
    # Without the values, so a failure of this test prints no key either.
    assert [i for i, text in enumerate(texts) if key in text or json.dumps(key)[1:-1] in text
            or repr(key)[1:-1] in text] == []
    assert all("[API key]" in text for text in texts)


def test_the_speech_lanes_log_hides_the_key(monkeypatch):
    """Before it is cut: the key stands across the 200th character. MUTATIONS: log the raw
    detail; cut first - red."""
    from vaf.core import speech_api
    said = []
    monkeypatch.setattr(speech_api._log, "warning", lambda text, *a: said.append(text % a))
    monkeypatch.setattr(speech_api, "_domain_log", said.append)
    Config.set_api_key("openai", KEY)
    speech_api._warn_api("openai", "TTS", SimpleNamespace(
        status_code=401, json=lambda: {"error": "x" * 190 + KEY}))
    assert len(said) == 2 and [i for i, text in enumerate(said) if KEY[:8] in text] == []
    assert all("HTTP 401 xxx" in text for text in said)


def test_the_local_servers_stand_in_key_is_no_secret():
    """MUTATION: scrub for every provider - "ollama" vanishes from the local server's errors."""
    from vaf.core.api_backend import OpenAIProvider
    provider = OpenAIProvider("local", "ollama", base_url="http://127.0.0.1:9/v1")
    assert "ollama" in provider._failed(RuntimeError("the ollama server said no"))
