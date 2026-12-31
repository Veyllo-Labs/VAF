# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What is one for the whole installation is changed by an administrator only: the voice service,
a tool's training record, the co-author line of commits, the machine's own player; and the source
of a custom tool is an administrator's to read.

Requests go through the real routers with a signed-in account on the request, frames through a
real `/ws` connection. Nothing here reaches a container, a model or a sound device."""
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request
from starlette.testclient import TestClient

from test_messenger_subkeys_route_owned import LOCAL_ADMIN, NON_ADMIN, SECOND_ADMIN
from vaf.harness import web_server as ws


def _client(user) -> TestClient:
    from vaf.api import tts_routes
    app = FastAPI()

    @app.middleware("http")
    async def signed_in(request: Request, call_next):
        if user is not None:
            request.state.user = dict(user)
        return await call_next(request)

    app.include_router(ws.router)
    app.include_router(tts_routes.router)
    return TestClient(app)


@pytest.fixture
def reached(monkeypatch):
    """The route bodies replaced by their first step, which records that it was reached."""
    from vaf.api import tts_routes
    calls = []

    def stop(name):
        def _stop(*_a, **_k):
            calls.append(name)
            raise RuntimeError("reached")
        return _stop

    class NoContainer:
        def __init__(self, *_a, **_k):
            calls.append("tts")
            raise httpx.RequestError("reached")

    monkeypatch.setattr(tts_routes, "httpx", SimpleNamespace(AsyncClient=NoContainer,
                                                             RequestError=httpx.RequestError))
    monkeypatch.setattr(ws, "get_web_interface", stop("server"))
    monkeypatch.setattr("vaf.core.log_helper.append_domain_log", stop("server"))
    return calls


WRITES = [("/api/tts/install", {"language": "de"}), ("/api/tts/uninstall", {"language": "de"}),
          ("/api/tts/config", {"speech_tts_language": "de"}),
          ("/api/whare_wananga/train/demo", None)]


@pytest.mark.parametrize("path, body", WRITES, ids=[p for p, _ in WRITES])
def test_only_an_administrator_changes_it(reached, path, body):
    """MUTATION: take the dependency off one route - its row is red."""
    answer = _client(NON_ADMIN).post(path, json=body)
    assert answer.status_code == 403 and answer.json()["detail"] == "Only an admin can do this."
    assert reached == []
    for admin in (LOCAL_ADMIN, SECOND_ADMIN, None):       # None: the tokenless desktop
        assert _client(admin).post(path, json=body).status_code not in (401, 403, 404, 405, 422)
    assert reached


def test_the_source_of_a_custom_tool_is_an_administrators_to_read(monkeypatch):
    """A built-in tool's source is public code and stays open. MUTATIONS: no check; the check for
    every tool - each red."""
    from vaf.core import custom_tools_registry
    monkeypatch.setattr(custom_tools_registry, "get_tool_manifest_entry",
                        lambda name: {"name": name} if name == "own_tool" else None)
    monkeypatch.setattr(ws, "get_web_interface", lambda: SimpleNamespace(agent=None, agents=[]))
    assert _client(NON_ADMIN).get("/api/tools/own_tool/source").status_code == 403
    assert _client(SECOND_ADMIN).get("/api/tools/own_tool/source").status_code != 403
    assert _client(NON_ADMIN).get("/api/tools/read_file/source").status_code != 403


@pytest.mark.parametrize("who, stopped", [(NON_ADMIN, 0), (LOCAL_ADMIN, 1), (SECOND_ADMIN, 1)],
                         ids=["member", "owner", "second-admin"])
def test_another_account_does_not_stop_the_machines_player(monkeypatch, who, stopped):
    """MUTATION: drop the condition - the member's row is red."""
    import jwt

    import vaf.auth.crypto as crypto
    from server_app import shared_app
    from vaf.core.speech import SpeechManager
    calls = []
    monkeypatch.setattr(SpeechManager, "get_instance",
                        classmethod(lambda cls: SimpleNamespace(stop=lambda: calls.append(1))))
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "7", **who}, "s" * 32, algorithm="HS256")
    with TestClient(shared_app(), client=("127.0.0.1", 40000)).websocket_connect(f"/ws?token={token}") as sock:
        sock.send_text(json.dumps({"type": "stop_speech"}))
        # A frame that is always answered: once its answer is here, the one before was handled.
        sock.send_text(json.dumps({"type": "save_config", "config": None}))
        for _ in range(100):
            if sock.receive_json().get("type") == "config_saved":
                break
        else:
            pytest.fail("no answer")
    assert len(calls) == stopped


def test_the_co_author_line_is_an_administrators_and_the_refusal_can_be_passed_on():
    """MUTATION: drop `admin_only` - red."""
    from vaf.core.tool_contract import evaluate_tool_policy
    from vaf.tools.git_coauthor import SetGitCoauthorTool

    def ask(is_admin):
        return evaluate_tool_policy("set_git_coauthor", SetGitCoauthorTool(), "web", False,
                                    is_admin=is_admin)
    refused = ask(False)
    assert refused.blocked and "only an administrator of this VAF can do this" in refused.reason
    assert not ask(True).blocked
