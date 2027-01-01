# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The HTTP routes VAF promises to other people's interfaces answer what the promise says.

`HTTP_ROUTES` (vaf/harness/ws_protocol.py) names them, docs/BUILD_YOUR_OWN_UI.md describes them, and
`protocolVersion` covers them. Here the real routes answer, in process: the first setup of a VAF, both
ways to sign in, a step that took too long, a code used twice, a file, and the version.

WHEN A TEST HERE GOES RED, an interface somebody else wrote may stop working. Send the old field as
before and the new one beside it, or raise `PROTOCOL_VERSION`, change the table and write under
"Breaking changes" in CHANGELOG.md who is affected and what to do.
"""
import re
from types import SimpleNamespace

import pyotp
import pytest

import auth_harness
from _value_types import admits
from server_app import shared_app

from vaf.harness.ws_protocol import HTTP_ROUTES, PROTOCOL_VERSION, VALUE_TYPE_NAMES

PASSWORD = "correct horse battery"


@pytest.fixture
def world(monkeypatch):
    """The sign-in routes over accounts in memory; `ask` is a request whose answer is held against
    the table, and `met` collects the fields and codes that were seen."""
    from vaf.auth import account_seal, user_admin
    from vaf.core.config import Config
    harness = auth_harness.Harness(monkeypatch)
    # What the first setup writes beside the account: the settings, the key store, a folder.
    saved: dict = {}
    monkeypatch.setattr(Config, "load", staticmethod(lambda *_a, **_k: dict(saved)))
    monkeypatch.setattr(Config, "save", staticmethod(lambda c, *_a, **_k: saved.update(c)))
    monkeypatch.setattr(account_seal, "admin_established", lambda: False)
    monkeypatch.setattr(account_seal, "mark_admin_established", lambda: None)
    monkeypatch.setattr(user_admin, "_prepare_user_home", lambda *_a, **_k: None)
    met: set = set()

    def ask(client, route, status=200, headers=None, **body):
        method, path = route.split(" ")
        answer = client.request(method, path, headers=headers, **({"json": body} if body else {}))
        assert answer.status_code == status, (route, answer.status_code, answer.text)
        held(route, answer, met)
        return answer
    return SimpleNamespace(harness=harness, ask=ask, met=met)


def _on_this_machine():
    from starlette.testclient import TestClient
    return TestClient(shared_app(), client=auth_harness.PROXY_PEER, base_url="http://127.0.0.1")


def held(route, answer, met):
    """Every declared field of `route` in `answer`, with its type; or a failure's declared code."""
    row, said = HTTP_ROUTES[route], answer.json()
    if answer.status_code != 200:
        if said.get("code"):
            assert said["code"] in row["codes"], (route, said)
            met.add((route, said["code"]))
        for field in set(row["answers"]) & set(said):
            assert admits(row["answers"][field].removesuffix("?"), said[field]), (route, field)
            met.add((route, field))
        return
    for field, token in row["answers"].items():
        if field in said:
            assert admits(token.removesuffix("?"), said[field]), (route, field, said[field])
            met.add((route, field))
        else:
            assert token.endswith("?"), f"{route} no longer answers {field}: {sorted(said)}"


def test_the_sign_in_routes_answer_what_is_promised(world, monkeypatch):
    """The first account, the second step, both sign-ins, the account and the way out. Every
    declared field and code is met at least once. MUTATIONS: rename `temp_token` in the answer of
    login; leave `protocolVersion` out of needs-setup; answer `sign_in_expired` under another
    name; answer `needs_setup` as text - red."""
    ask, client = world.ask, world.harness.client(None)
    assert ask(client, "GET /api/auth/needs-setup").json()["needs_setup"] is True
    step = ask(client, "POST /api/auth/bootstrap", username="carol", password=PASSWORD).json()
    bearer = {"Authorization": f"Bearer {step['temp_token']}"}
    secret = ask(client, "POST /api/auth/setup-2fa", headers=bearer).json()["secret"]
    code = pyotp.TOTP(secret).now()
    enrolled = ask(client, "POST /api/auth/verify-2fa", code=code, temp_token=step["temp_token"],
                   backup_codes=True).json()
    assert enrolled["ok"] is True and len(enrolled["backup_codes"]) == 10
    assert ask(client, "GET /api/auth/needs-setup").json()["needs_setup"] is False
    ask(client, "GET /api/auth/me")
    ask(client, "POST /api/auth/logout")

    again = world.harness.client(None)
    ask(again, "GET /api/auth/me", 401)
    ask(again, "POST /api/auth/login", 401, username="carol", password="wrong")
    second = ask(again, "POST /api/auth/login", username="carol", password=PASSWORD).json()
    assert second["requires_2fa"] is True and second["needs_2fa_setup"] is False
    ask(again, "POST /api/auth/verify-2fa", 400, code=code, temp_token=second["temp_token"])
    ask(again, "POST /api/auth/verify-2fa", 401, code=code, temp_token="no token at all")
    paper = enrolled["backup_codes"][0]
    ask(again, "POST /api/auth/verify-2fa", code=paper, temp_token=second["temp_token"])
    ask(again, "POST /api/auth/verify-2fa", 400, code=paper, temp_token=second["temp_token"])

    world.harness.add_user("alice", PASSWORD, no_second_factor=True)
    signed_in = ask(world.harness.client(None), "POST /api/auth/login", username="alice", password=PASSWORD)
    assert signed_in.json()["user"]["username"] == "alice"

    from vaf.api import auth_routes
    with monkeypatch.context() as meanwhile:            # the account changes before the session opens
        meanwhile.setattr(auth_routes, "_granted_for", lambda user: object())
        ask(world.harness.client(None), "POST /api/auth/login", 401, username="alice", password=PASSWORD)

    # A password an administrator set is replaced before the first session, without a second factor
    # right after the password, with one after its code.
    desk = world.harness.client(None)
    temporary = desk.post(f"/api/users/{world.harness.user('alice').id}/reset-password").json()["temporary_password"]
    new = world.harness.client(None)
    due = ask(new, "POST /api/auth/login", 403, username="alice", password=temporary).json()
    choose = "POST /api/auth/choose-password"
    ask(new, choose, 401, temp_token="no token at all", new_password="a whole new password")
    for refused in (temporary, "short", "password1234"):
        ask(new, choose, 400, temp_token=due["temp_token"], new_password=refused)
    assert ask(new, choose, temp_token=due["temp_token"], new_password="a whole new password").json()["ok"] is True
    temporary = desk.post(f"/api/users/{world.harness.user('carol').id}/reset-password").json()["temporary_password"]
    second = ask(new, "POST /api/auth/login", username="carol", password=temporary).json()
    due = ask(new, "POST /api/auth/verify-2fa", 403, code=auth_harness.code_at(secret, 1),
              temp_token=second["temp_token"]).json()
    from vaf.auth import sign_in_state
    monkeypatch.setattr(sign_in_state, "codes_left", lambda user: 0)     # all ten are used
    made = ask(new, choose, temp_token=due["temp_token"], new_password="a whole new password",
               backup_codes=True).json()
    assert len(made["backup_codes"]) == 10

    from vaf.auth import crypto, second_factor

    def _away(**_k):
        raise crypto.KeyStoreUnavailable("its file is away")
    monkeypatch.setattr(second_factor, "need_keys", _away)
    ask(new, "POST /api/auth/login", 503, username="alice", password="a whole new password")
    ask(new, "POST /api/auth/setup-2fa", 503, headers=bearer)
    ask(new, "POST /api/auth/verify-2fa", 503, code="123456", temp_token=second["temp_token"])
    ask(new, choose, 503, temp_token=due["temp_token"], new_password="a whole new password")

    promised = {(route, name) for route, row in HTTP_ROUTES.items() if "/api/auth/" in route
                for name in (*row["answers"], *row["codes"])}
    assert promised == world.met, sorted(promised ^ world.met)


def test_the_bodies_take_exactly_what_the_table_says():
    """A field without `?` is required and no other is. MUTATIONS: make `setup_code` required;
    give `LoginRequest` a new required field - red."""
    from vaf.api import auth_routes
    for route, model in (("login", auth_routes.LoginRequest),
                         ("verify-2fa", auth_routes.Verify2FARequest),
                         ("bootstrap", auth_routes.BootstrapRequest),
                         ("choose-password", auth_routes.ChoosePasswordRequest)):
        sends = HTTP_ROUTES[f"POST /api/auth/{route}"]["sends"]
        fields = model.model_fields
        assert set(sends) <= set(fields), route
        assert {name for name, token in sends.items() if not token.endswith("?")} == {
            name for name, field in fields.items() if field.is_required()}, route


def test_every_promised_route_is_there_with_its_query():
    """In the server's own list, by method and path. MUTATION: rename the parameter of
    `/api/file` - red."""
    paths = shared_app().openapi()["paths"]
    for route, row in HTTP_ROUTES.items():
        method, path = route.split(" ")
        operation = paths[path][method.lower()]
        if method == "GET" and row["sends"]:
            required = {p["name"] for p in operation["parameters"] if p["in"] == "query" and p.get("required")}
            assert required == {n for n, token in row["sends"].items() if not token.endswith("?")}


def test_a_file_is_answered_as_it_is(tmp_path, monkeypatch):
    """`GET /api/file?path=` gives the file itself. MUTATION: answer JSON - red."""
    from vaf.core.platform import Platform
    path = tmp_path / "tea list.txt"
    path.write_text("tea", encoding="utf-8")
    monkeypatch.setattr(Platform, "served_file_roots", staticmethod(lambda: [tmp_path.resolve()]))
    answer = _on_this_machine().get("/api/file", params={"path": str(path)})
    assert answer.status_code == 200 and answer.text == "tea", answer.text


def test_the_number_is_the_same_in_all_three_places(world, monkeypatch):
    """A page reads it from `auth_state`, a program from `/api/version`, a sign-in page from each of
    the three answers of `needs-setup`: no account yet, an admin's account, and an installation
    whose key store remembers one. MUTATION: write 2 into one - red."""
    import ast
    import inspect

    from vaf.harness import web_server
    from vaf.version import __version__
    said = _on_this_machine().get("/api/version")
    held("GET /api/version", said, world.met)
    assert said.json() == {"version": __version__, "protocolVersion": PROTOCOL_VERSION}
    client = world.harness.client(None)
    for empty in (True, False):
        answer = client.get("/api/auth/needs-setup").json()
        assert (answer["needs_setup"], answer["protocolVersion"]) == (empty, PROTOCOL_VERSION)
        if empty:
            world.harness.add_user("carol", PASSWORD, role="admin", totp=True)
    from vaf.auth import account_seal
    monkeypatch.setattr(account_seal, "admin_established", lambda: True)
    assert client.get("/api/auth/needs-setup").json()["protocolVersion"] == PROTOCOL_VERSION
    greeting = [node for node in ast.walk(ast.parse(inspect.getsource(web_server)))
                if isinstance(node, ast.Dict)
                and any(isinstance(k, ast.Constant) and k.value == "protocolVersion" for k in node.keys)]
    assert len(greeting) == 2       # auth_state and /api/version
    for node in greeting:
        value = dict(zip((getattr(k, "value", None) for k in node.keys), node.values))["protocolVersion"]
        assert isinstance(value, ast.Name) and value.id == "PROTOCOL_VERSION"
    assert PROTOCOL_VERSION == 1


def test_the_table_is_written_in_the_grammar():
    """Fields in the value types of the message tables, one `?` at the end at most, names a
    client can write. MUTATION: `"boolean"` for a type - red."""
    for route, row in HTTP_ROUTES.items():
        assert re.fullmatch(r"(GET|POST) /api/[a-z0-9/-]+", route), route
        assert set(row) == {"sends", "answers", "codes"}
        for token in (*row["sends"].values(), *row["answers"].values()):
            assert set(token.removesuffix("?").split("|")) <= set(VALUE_TYPE_NAMES), (route, token)
