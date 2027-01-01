# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Who a request belongs to has one reader (vaf/auth/caller.py), and so has the token it carries
(vaf/auth/access_token.py).

First what the readers answer, through the real server where a door or a route is involved. Then the
guard: a syntax-tree walk over `vaf/` that finds a second reader, a second name for the cookie, a
second place that decodes, and a name or a scope filled in behind an account that already has both.
Each rule of the guard is held against planted samples it must find.

The owner of the machine is called `dana` here. Under `admin` a hand-written "admin" and the
configured name look the same."""
import ast
import asyncio
import importlib
import json
import os
import random
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.testclient import TestClient

from server_app import shared_app
from vaf.auth import access_token, caller
from vaf.auth.caller import UNLINKED_SIGN_IN
from vaf.core.config import Config

ROOT = Path(__file__).resolve().parents[1]
OWNER_SCOPE = "0d0e0f00-0000-4000-8000-00000000da7a"
ALICE = "ab12cd34-0000-4000-8000-0000000000a1"
SECRET = "s" * 48
LAN = ("192.168.1.50", 40000)
HERE = ("127.0.0.1", 40000)


@pytest.fixture
def machine(monkeypatch):
    """Owner `dana`; Local Network as the test sets it; a known signing secret; an account store
    that lets every account and session stand; no security event leaves the test."""
    import vaf.auth.crypto as crypto
    import vaf.auth.middleware as middleware
    settings = {"local_admin_username": "dana", "local_admin_scope_id": OWNER_SCOPE,
                "local_network_enabled": False}
    read = Config.get.__func__
    monkeypatch.setattr(Config, "get", classmethod(
        lambda cls, key, default=None: settings[key] if key in settings else read(cls, key, default)))
    monkeypatch.setattr(crypto, "_get_jwt_secret", lambda: SECRET)
    events = []
    monkeypatch.setattr("vaf.core.security_events.log_security_event",
                        lambda kind, **f: events.append((kind, f)))

    async def stands(*_a, **_k):
        return True
    monkeypatch.setattr(middleware, "token_account_stands", stands)
    return SimpleNamespace(settings=settings, events=events)


def _request(identity="none"):
    return SimpleNamespace(state=SimpleNamespace() if identity == "none" else SimpleNamespace(user=identity))


def _signed(**claims) -> str:
    import jwt
    body = {"type": "access", "is_2fa_verified": True, "sub": "7", "role": "admin", **claims}
    return jwt.encode({k: v for k, v in body.items() if v != "missing"}, SECRET, algorithm="HS256")


# -- the machine itself ------------------------------------------------------------------------

READERS = ["config", "contact", "user_persona", "supervisor", "app_link", "brain", "calendar", "cloud",
           "email", "front_office", "ftp", "github", "inbox", "mail", "mcp", "outbox", "sandbox",
           "secrets", "security", "ssh", "telegram"]


@pytest.mark.parametrize("network", [False, True], ids=["this-machine-only", "network"])
def test_a_request_without_a_sign_in_is_the_owner_by_their_own_name(machine, network):
    """MUTATION: `"username": "admin"` in `request_account`, or a reader of its own in one of the
    modules - red."""
    machine.settings["local_network_enabled"] = network
    owner = {"user_id": "", "user_scope_id": OWNER_SCOPE, "username": "dana", "role": "admin"}
    assert caller.request_account(_request()) == owner
    assert caller.request_account(_request({})) == owner and caller.request_account(_request("x")) == owner
    assert caller.caller_is_admin(_request())
    user_routes = importlib.import_module("vaf.api.user_routes")
    assert user_routes.require_admin(_request()) == owner
    for module in [f"vaf.api.{name}_routes" for name in READERS] + ["vaf.api.user_routes", "vaf.harness.web_server"]:
        assert importlib.import_module(module).request_account is caller.request_account, module
    # The WhatsApp routes add a code to the refusal and nothing else.
    whatsapp = importlib.import_module("vaf.api.whatsapp_routes")
    assert whatsapp.request_account(_request()) == owner


def _asked(monkeypatch):
    """Which name or scope the stores behind a few real routes are asked for."""
    from vaf.api import contact_routes, inbox_routes, secrets_routes, user_persona_routes
    seen = []

    class Workspace:
        def __init__(self, name):
            seen.append(name)

        def __getattr__(self, _):
            return lambda: {}
    monkeypatch.setattr(user_persona_routes, "get_user_workspace", Workspace)
    monkeypatch.setattr(contact_routes, "list_contacts", lambda *a, **k: seen.append((a, k)) or [])
    monkeypatch.setattr("vaf.core.user_secrets.names",
                        lambda **who: seen.append((who["username"], who["user_scope_id"])) or [])
    monkeypatch.setattr("vaf.core.inbox.list_conversations",
                        lambda name, scope, **_k: seen.append((name, scope)) or {"rows": [], "counts": {}})
    monkeypatch.setattr(inbox_routes, "_status", lambda name, scope: seen.append((name, scope)) or {})
    monkeypatch.setattr("vaf.core.user_notifications.get_notifications",
                        lambda scope, limit=50: seen.append(scope) or [])
    return seen


PATHS = ["/api/user/persona", "/api/contacts", "/api/secrets", "/api/inbox", "/api/notifications"]


@pytest.mark.parametrize("network", [False, True], ids=["this-machine-only", "network"])
def test_the_real_routes_ask_their_stores_for_the_owner(machine, monkeypatch, network):
    """MUTATION: name the owner "admin" in `request_account` - red."""
    machine.settings["local_network_enabled"] = network
    seen = _asked(monkeypatch)
    for path in PATHS:
        assert TestClient(shared_app(), client=HERE).get(path).status_code == 200, path
    told = json.dumps(seen, default=str)
    assert "dana" in told and OWNER_SCOPE in told and '"admin"' not in told
    assert len(seen) >= len(PATHS)


def test_the_memory_stays_closed_without_a_sign_in_while_the_network_is_on(machine):
    """MUTATION: answer the owner there with Local Network on, or take an unusable scope for "no
    sign-in" - red."""
    from uuid import UUID

    from vaf.memory.routes import get_current_user_scope
    ask = lambda identity="none": asyncio.run(get_current_user_scope(_request(identity)))  # noqa: E731
    alice = {"user_scope_id": ALICE, "username": "alice", "role": "user"}
    for network in (False, True):
        machine.settings["local_network_enabled"] = network
        assert ask() == (None if network else UUID(OWNER_SCOPE))
        assert ask(alice) == UUID(ALICE)
        for scope in ("not-a-uuid", "", None):
            with pytest.raises(HTTPException) as refused:
                ask({**alice, "user_scope_id": scope})
            assert (refused.value.status_code, refused.value.detail) == (400, UNLINKED_SIGN_IN)


# -- a sign-in that does not say whose it is ---------------------------------------------------

BLANKS = [("missing", "missing"), ("empty", ""), ("blank", "  "), ("null", None)]
HALF = [pytest.param({key: value, other: good}, id=f"{key}-{shape}")
        for key, other, good in (("user_scope_id", "username", "alice"), ("username", "user_scope_id", ALICE))
        for shape, value in BLANKS]


@pytest.mark.parametrize("claims", HALF)
def test_the_readers_refuse_half_an_account(machine, claims):
    """MUTATION: fill the missing half in with the owner's; decide `caller_is_admin` by the role
    alone - red."""
    from vaf.api.user_routes import require_admin
    identity = {k: v for k, v in {"user_id": "7", "role": "admin", **claims}.items() if v != "missing"}
    request = _request(identity)
    for reader in (caller.request_account, require_admin):
        with pytest.raises(HTTPException) as refused:
            reader(request)
        assert (refused.value.status_code, refused.value.detail) == (400, UNLINKED_SIGN_IN)
    assert caller.caller_is_admin(request) is False


@pytest.mark.parametrize("client", [LAN, HERE], ids=["from-the-network", "from-this-machine"])
@pytest.mark.parametrize("claims", HALF)
def test_the_door_refuses_a_token_that_names_no_account(machine, monkeypatch, claims, client):
    """Also from this machine: without its token the request would be the owner's. No store is
    asked, and a cookie is deleted. MUTATION: let the door fall through for this machine - red."""
    machine.settings["local_network_enabled"] = True
    seen = _asked(monkeypatch)
    token = _signed(**claims)
    for path in PATHS:
        answer = TestClient(shared_app(), client=client).get(
            path, headers={"Cookie": f"vaf_token={token}"})
        assert (answer.status_code, answer.json()["detail"]) == (400, UNLINKED_SIGN_IN), path
        assert "max-age=0" in answer.headers["set-cookie"].lower()
    bearer = TestClient(shared_app(), client=client).get(PATHS[0], headers={"Authorization": f"Bearer {token}"})
    assert bearer.status_code == 400 and "set-cookie" not in bearer.headers
    assert seen == []
    assert machine.events and all(kind == "token_rejected" and f["detail"] == "token without an account"
                                  for kind, f in machine.events)


def test_a_whole_sign_in_acts_for_its_account(machine, monkeypatch):
    machine.settings["local_network_enabled"] = True
    seen = _asked(monkeypatch)
    token = _signed(user_scope_id=ALICE, username="alice", role="User")
    for path in PATHS:
        answer = TestClient(shared_app(), client=LAN).get(path, headers={"Authorization": f"bearer {token}"})
        assert answer.status_code == 200, path
    told = json.dumps(seen, default=str)
    assert "alice" in told and ALICE in told and OWNER_SCOPE not in told and "dana" not in told
    assert caller.request_account(_request({"user_id": 7, "user_scope_id": f" {ALICE} ", "username": "alice",
                                            "role": " User "})) == {
        "user_id": "7", "user_scope_id": ALICE, "username": "alice", "role": "user"}
    assert caller.request_account(_request({"user_scope_id": ALICE, "username": "alice"}))["role"] == "user"


# -- where the name shows ----------------------------------------------------------------------

def test_the_security_log_names_the_owner(machine, monkeypatch):
    """A real admin route without a sign-in. MUTATION: name the owner "admin" - red."""
    import vaf.core.skills_registry as skills
    monkeypatch.setattr(skills, "get_skill_manifest_entry", lambda sid: {"id": sid})
    monkeypatch.setattr(skills, "set_skill_quarantined", lambda sid, reason: None)
    answer = TestClient(shared_app(), client=HERE).post("/api/security/skills/demo/isolate")
    assert answer.status_code == 200, answer.text
    assert [f["username"] for kind, f in machine.events if kind == "skill_quarantined"] == ["dana"]


def test_a_background_run_keeps_the_name_it_was_bound_to(machine, monkeypatch, tmp_path):
    """The run's messenger, its send guard and its profile are the account's own, whatever the
    loaded chat leaves on the agent. MUTATION: put `getattr(agent, "_current_username", None) or
    get_local_admin_username()` back in any one of the three places - red."""
    import _thinking_run_harness as harness
    import vaf.auth.user_workspace as workspaces
    import vaf.core.messaging_connections as connections
    import vaf.memory.rag as rag

    class Nameless(harness.ScriptedModel):
        """The agent has lost its name by the time it is asked."""
        _current_username = property(lambda self: None, lambda self, value: None)

        def __init__(self, *a, **k):
            super().__init__(*a, **k)

    go = harness.thinking_run(monkeypatch, tmp_path, username="alice")
    import vaf.core.agent as agent_mod
    monkeypatch.setattr(agent_mod, "Agent", Nameless)
    messenger, profiles = [], []
    monkeypatch.setattr(connections, "get_messaging_connections",
                        lambda **kw: messenger.append(kw["username"]) or {})
    real = workspaces.get_user_workspace
    monkeypatch.setattr(workspaces, "get_user_workspace", lambda name: profiles.append(name) or real(name))
    monkeypatch.setattr(rag, "turn_memory_context", lambda *a, **k: "")
    go(memory_enabled=True)
    assert len(messenger) >= 2 and set(messenger) == {"alice"}
    assert "alice" in profiles and not {"dana", "admin"} & set(profiles)


def test_a_workflow_of_a_nameless_agent_is_named_from_its_scope(machine):
    """Through the real engine, down to what a step's tool is handed: an account whose name is not
    known gets its own `scope_...` name, the owner's scope the owner's. MUTATION: `or "admin"`
    behind the agent's name in the workflow builder, or drop `resolve_caller_username` from
    `WorkflowEngine` - red."""
    from vaf.tools.agent_workflow_builder import AgentWorkflowBuilderTool
    from vaf.tools.base import BaseTool
    got = []

    class Probe(BaseTool):
        name = "zz_probe"
        description = "says who it runs for"
        identity_kwargs = ("user_scope_id", "username")
        parameters = {"type": "object", "properties": {"q": {"type": "string"}}}

        def run(self, **kwargs):
            got.append((kwargs.get("username"), kwargs.get("user_scope_id")))
            return "ok"

    for scope, name in ((ALICE, f"scope_{ALICE[:8]}"), (OWNER_SCOPE, "dana")):
        got.clear()
        said = AgentWorkflowBuilderTool().run(
            action="run_temp", name="demo", skip_validation=True,
            steps=[{"input": '{"q": "x"}', "tool": "zz_probe", "output": "w"},
                   {"input": '{"q": "y"}', "tool": "zz_probe", "output": "v"}],
            _agent=SimpleNamespace(tools={"zz_probe": Probe()}, current_session_id=None,
                                   _current_user_scope_id=scope))
        assert got == [(name, scope)] * 2, said


def test_an_owner_without_a_usable_scope_setting_still_has_a_scope(machine):
    """A blank setting counts as none. The mail store refuses to open without a scope.
    MUTATION: strip after the fallback in `get_local_admin_scope_id` - red."""
    from vaf.core.config import LEGACY_LOCAL_ADMIN_SCOPE_ID
    for blank in (None, "", "  "):
        machine.settings["local_admin_scope_id"] = blank
        assert caller.request_account(_request())["user_scope_id"] == LEGACY_LOCAL_ADMIN_SCOPE_ID
        answer = TestClient(shared_app(), client=HERE, raise_server_exceptions=False).get("/api/mail/ops")
        assert answer.status_code == 200


def test_a_blank_owner_name_counts_as_none(machine):
    """MUTATION: strip after the fallback in `get_local_admin_username` - red."""
    from vaf.core.config import get_local_admin_username
    for blank in (None, "", "  "):
        machine.settings["local_admin_username"] = blank
        assert get_local_admin_username() == "admin"


@pytest.mark.parametrize("identity, asked_for", [
    ("none", "dana"),
    ({"user_id": "0a0b0c00-0000-4000-8000-000000000001"}, "0a0b0c00000040008000000000000001"),
    ({"user_id": None}, None), ({"user_id": ""}, None), ({"user_id": "7"}, None), ({}, None),
], ids=["no-sign-in", "an-id", "null-id", "empty-id", "no-uuid", "no-id"])
def test_an_own_account_route_never_takes_a_sign_in_for_the_owner(machine, identity, asked_for):
    """MUTATION: ask for the owner whenever there is no `user_id` - red."""
    from vaf.api.auth_routes import _caller_account
    asked = []

    class Db:
        async def execute(self, query):
            asked.append(str(query.compile(compile_kwargs={"literal_binds": True})))
            return SimpleNamespace(scalar_one_or_none=lambda: "row", all=lambda: [("dana", "row")])
    if identity != "none":
        identity = {"user_scope_id": ALICE, "username": "alice", "role": "user", **identity}
    row = asyncio.run(_caller_account(Db(), _request(identity)))
    if asked_for is None:
        assert row is None and asked == []
    else:
        assert row == "row" and len(asked) == 1 and asked_for in asked[0].replace("-", "")


def test_the_room_door_refuses_when_the_secret_cannot_be_read(machine, monkeypatch):
    """MUTATION: let a verifier's error through in `wire.resolve_account` - red."""
    import vaf.auth.crypto as crypto
    import vaf.main
    from vaf.core.a2a import wire

    # Set here: its registration at import is undone when a test that swapped it imported it first.
    monkeypatch.setattr(wire, "_verifier", vaf.main._a2a_credential_verifier)

    def gone():
        raise RuntimeError("the keyring is locked")
    monkeypatch.setattr(crypto, "_get_jwt_secret", gone)
    with pytest.raises(wire.HandshakeRefused, match="could not be checked"):
        wire.resolve_account("a.b.c", client_ip="127.0.0.1")


# -- fuzz --------------------------------------------------------------------------------------

DRAWS = int(os.environ.get("VAF_TOKEN_FUZZ_DRAWS", "500"))
CLAIM_DRAWS = int(os.environ.get("VAF_CLAIMS_FUZZ_DRAWS", "500"))


def test_fuzz_the_presented_token():
    """Oracle: the text after "bearer" in any case and blanks, else the cookie. And where the
    scheme is spelled exactly `Bearer `, what a plain prefix cut finds is found too."""
    rng = random.Random(436)
    for _ in range(DRAWS):
        scheme = rng.choice(["Bearer", "bearer", "BEARER", "bEaReR", "Basic", "Bearerx", "Digest", "", "T"])
        gap = rng.choice([" ", "  ", "\t", "", " \t "])
        value = rng.choice(["T", "a.b.c", "", "  ", "a b", "Bearer", "x" * rng.randint(1, 40)])
        header = rng.choice(["", " "]) + scheme + gap + value + rng.choice(["", " ", "\t"])
        cookie = rng.choice([None, "", " ", "C", " C ", "c.o.k"])
        headers = rng.choice([{}, {"Authorization": header}, {"Authorization": header}])
        conn = SimpleNamespace(headers=headers, cookies={} if cookie is None else {"vaf_token": cookie})
        text = headers.get("Authorization", "").strip()
        rest = text[6:]
        bearer = rest.strip() if text[:6].lower() == "bearer" and rest[:1].isspace() else ""
        wanted = bearer or (cookie or "").strip()
        assert access_token.presented_token(conn) == wanted, (headers, cookie)
        assert access_token.bearer_token(conn) == bearer, headers
        plain = headers.get("Authorization", "")
        if plain.startswith("Bearer ") and plain[7:].strip():
            assert access_token.presented_token(conn) == plain[7:].strip()


def test_fuzz_the_claims_that_let_somebody_in(machine):
    """MUTATION: drop any one of the four questions in `access_claims` - red."""
    import jwt
    rng = random.Random(436)
    values = ["missing", None, "", " ", "x", ALICE, 0, 7, True, False, [], ["x"], {}, {"a": 1}, "access", "refresh"]
    let_in = 0
    for _ in range(CLAIM_DRAWS):
        good = {"type": "access", "is_2fa_verified": True, "user_scope_id": ALICE, "username": "alice"}
        for key in rng.sample(sorted(good), rng.randint(0, 3)):
            good[key] = rng.choice(values)
        good["role"] = rng.choice(values)
        body = {k: v for k, v in good.items() if v != "missing"}
        claims, reason = access_token.access_claims(jwt.encode(body, SECRET, algorithm="HS256"))

        def said(key):
            return isinstance(body.get(key), str) and bool(body[key].strip())
        whole = (body.get("type") == "access" and body.get("is_2fa_verified") is True
                 and said("user_scope_id") and said("username"))
        assert (reason == "") is whole, body
        assert reason in ("", "invalid", "no_account", "second_factor")
        assert (claims is None) is (reason == "invalid")
        let_in += whole
    assert let_in > CLAIM_DRAWS // 10


def test_an_unreadable_secret_is_not_the_tokens_fault(machine, monkeypatch):
    """MUTATION: catch the secret's error inside `access_claims` - red."""
    import vaf.auth.crypto as crypto

    def gone():
        raise RuntimeError("the keyring is locked")
    monkeypatch.setattr(crypto, "_get_jwt_secret", gone)
    with pytest.raises(RuntimeError, match="locked"):
        access_token.access_claims("a.b.c")
    assert crypto.decode_token("a.b.c") is None


# -- the guard ---------------------------------------------------------------------------------

SINGLE = {"user", "user_id", "username", "role", "user_scope_id"}
READS_THE_CALLER = "vaf/auth/caller.py"
ROUTES_AND_SOCKETS = ("vaf/memory/routes.py", "vaf/harness/web_server.py")
BACKGROUND = ("vaf/core/thinking_mode.py", "vaf/tools/agent_workflow_builder.py")

# (file, what stands there): why it may. An entry nothing uses any more fails.
REVIEWED = {
    ("vaf/core/api_backend.py", "header", "auth == 'bearer'"):
        "how a provider's own API wants its key sent, not a header that came in",
    ("vaf/api/config_routes.py", "header", "auth == 'bearer'"):
        "the same, for the key test of the settings",
    ("vaf/harness/web_server.py", "header", "auth == 'bearer'"):
        "the same, for the list of a provider's models",
    ("vaf/core/mcp_secrets.py", "header", "text.lower().startswith('bearer ')"):
        "the header the owner typed for a remote MCP server, on its way into the keyring",
    ("vaf/core/mcp_secrets.py", "header", "str(k).lower() == 'authorization'"): "the same header",
    ("vaf/core/mcp_secrets.py", "header", "str(k).lower() != 'authorization'"): "the same header",
    ("vaf/core/mcp_registry.py", "header", "str(k).lower() != 'authorization'"):
        "the headers VAF sends to a remote MCP server",
    ("vaf/api/supervisor_routes.py", "fallback",
     "names.get(str(scope), '') if scope else get_local_admin_username()"):
        "whose a stored chat is: one without a scope is the owner's",
    ("vaf/api/whatsapp_routes.py", "fallback", "wl_entry.get('vaf_username') or 'admin'"):
        "a stored number without a name is one the owner entered; not the caller",
    ("vaf/api/whatsapp_routes.py", "fallback", "e.get('vaf_username') or 'admin'"): "the same list",
    ("vaf/harness/web_server.py", "fallback", "payload.get('username') or 'admin'"):
        "a stored messenger reply; no code stores one (test_writing_routes_ask_whose.py)",
}
DECODES = {("vaf/auth/crypto.py", "decode_token"), ("vaf/auth/sessions.py", None),
           ("vaf/api/auth_routes.py", "_cookie_max_age_for"),
           ("vaf/api/auth_routes.py", "_second_factor_step_token")}


def _text(node) -> str:
    value = getattr(node, "value", None) if isinstance(node, ast.Constant) else None
    return value.decode("latin-1") if isinstance(value, bytes) else value if isinstance(value, str) else ""


def _key(node):
    """(what is read, by which text) for `x["text"]` and `x.get("text")`, else (None, "")."""
    if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
        return node.value, _text(node.slice)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args \
            and node.func.attr in ("get", "pop", "getlist"):
        return node.func.value, _text(node.args[0])
    return None, ""


class _File:
    """One module, with what its names stand for: `import ... as` names by the real name, and
    inside a function the names it gave to a request's state."""

    def __init__(self, source: str):
        self.tree = ast.parse(source)
        self.docs = {id(n.body[0].value) for n in ast.walk(self.tree)
                     if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                     and n.body and isinstance(n.body[0], ast.Expr)}
        self.real = {a.asname: a.name for n in ast.walk(self.tree)
                     if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names if a.asname}
        self.inside, self.states = {}, {}
        for fn in ast.walk(self.tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for n in ast.walk(fn):
                    self.inside.setdefault(id(n), []).append(fn.name)
        for n in ast.walk(self.tree):
            pairs = [(t, n.value) for t in n.targets] if isinstance(n, ast.Assign) else (
                [(n.target, n.value)] if isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value else [])
            for target, value in pairs:
                if isinstance(target, ast.Name) and self.is_state(value):
                    self.states.setdefault(self.function(n), set()).add(target.id)

    def function(self, node):
        """The innermost function `node` stands in, None at the top of the module."""
        return (self.inside.get(id(node)) or [None])[-1]

    def named(self, node) -> str:
        name = getattr(node, "attr", None) or getattr(node, "id", None) or ""
        return self.real.get(name, name) if isinstance(node, ast.Name) else name

    def is_state(self, node) -> bool:
        """`<x>.state`, `getattr(<x>, "state")`, `<x>.scope["state"]`, or a name given to one."""
        if isinstance(node, ast.Attribute):
            return node.attr == "state"
        if isinstance(node, ast.Name):
            return any(node.id in self.states.get(fn, ()) for fn in [None, *self.inside.get(id(node), [])])
        if isinstance(node, ast.Call) and self.named(node.func) == "getattr" and len(node.args) > 1:
            return _text(node.args[1]) == "state"
        of, key = _key(node)
        return key == "state" and self.named(of) == "scope"

    def is_the_owner(self, node) -> bool:
        return _text(node) == "admin" or (isinstance(node, ast.Call) and self.named(node.func) in (
            "get_local_admin_username", "get_local_admin_scope_id"))


def findings(source: str, rel: str) -> list:
    """(rule, text) for everything the four rules object to in one file, reviewed or not."""
    f = _File(source)
    routes = (rel.startswith("vaf/api/") and rel.endswith("_routes.py")) or rel in ROUTES_AND_SOCKETS
    token_reader = rel == "vaf/auth/access_token.py"
    out = []
    for n in ast.walk(f.tree):
        call = f.named(n.func) if isinstance(n, ast.Call) else ""
        args = [_text(a) for a in n.args] if call else []
        of, key = _key(n)
        where = (rel, f.function(n))
        found = None
        if isinstance(n, ast.Attribute) and n.attr in SINGLE and f.is_state(n.value):
            may = "vaf/auth/middleware.py" if isinstance(n.ctx, ast.Store) and n.attr == "user" else (
                None if isinstance(n.ctx, ast.Store) else READS_THE_CALLER)
            found = None if rel == may else "identity"
        elif (call in ("getattr", "setattr") and len(args) > 1 and args[1] in SINGLE and f.is_state(n.args[0])) or (
                key in SINGLE and f.is_state(of)):
            found = None if rel == READS_THE_CALLER else "identity"
        elif ("vaf_token" in _text(n) and id(n) not in f.docs) or (
                isinstance(n, ast.Attribute) and n.attr == "cookies" and isinstance(n.ctx, ast.Load)) or (
                call == "getattr" and args[1:2] == ["cookies"]):
            found = None if token_reader else "cookie"
        elif key.lower() == "authorization" or (
                isinstance(n, ast.arg) and n.arg.lower() == "authorization") or (
                isinstance(n, ast.Compare) and any(_text(a).strip().lower() in ("bearer", "authorization")
                                                   for a in [n.left, *n.comparators])) or (
                call in ("startswith", "replace", "removeprefix", "split", "partition")
                and any(a.strip().lower() == "bearer" for a in args)):
            found = None if token_reader else "header"
        elif isinstance(n, ast.ImportFrom) and n.module == "jwt" and any(a.name == "decode" for a in n.names):
            found = "decode"
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "decode" \
                and f.named(n.func.value) == "jwt":
            found = None if where == ("vaf/auth/crypto.py", "open_token") else "decode"
        elif call in ("second_factor_done", "open_token"):
            found = None if token_reader or where == ("vaf/auth/crypto.py", "decode_token") else "decode"
        elif call == "decode_token":
            found = None if {where, (rel, None)} & DECODES else "decode"
        elif routes and call == "get" and len(args) == 2 and args[0] == "username" and args[1]:
            found = "fallback"
        elif isinstance(n, (ast.BoolOp, ast.IfExp)):
            # `"admin" if x else "user"` is a role, not somebody's name.
            pairs = [(n.body, n.orelse), (n.orelse, n.body)] if isinstance(n, ast.IfExp) and not (
                _text(n.body) and _text(n.orelse)) else (
                list(zip(n.values, n.values[1:])) if isinstance(getattr(n, "op", None), ast.Or) else [])
            if any(f.is_the_owner(right) and (routes or (
                    rel in BACKGROUND and "_current_username" in ast.unparse(left))) for left, right in pairs):
                found = "fallback"
        if found:
            out.append((found, ast.unparse(n)))
    return out


def test_nothing_else_reads_who_is_asking():
    """MUTATION: write one of the planted samples below into any module of `vaf/` - red."""
    used, wrong = set(), []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        for rule, text in findings(path.read_text(encoding="utf-8"), rel):
            if (rel, rule, text) in REVIEWED:
                used.add((rel, rule, text))
            else:
                wrong.append(f"{rel}: {rule}: {text[:120]}")
    assert not wrong, "ask vaf/auth/caller.py or vaf/auth/access_token.py instead:\n" + "\n".join(wrong)
    assert used == set(REVIEWED), "reviewed entries nothing needs any more"


@pytest.mark.parametrize("rule, rel, code", [
    ("identity", "vaf/api/x_routes.py", 'user = getattr(request.state, "user", None)'),
    ("identity", "vaf/core/x.py", "scope = request.state.user_scope_id"),
    ("identity", "vaf/api/x_routes.py", 'who = getattr(getattr(request, "state", None), "user", None)'),
    ("identity", "vaf/api/x_routes.py", "request.state.user = {}"),
    ("identity", "vaf/auth/middleware.py", "request.state.username = name"),
    ("identity", "vaf/auth/middleware.py", "name = request.state.user"),
    ("cookie", "vaf/api/x_routes.py", 'COOKIE = "vaf_token"'),
    ("cookie", "vaf/harness/x.py", 'headers = {"Cookie": f"vaf_token={token}"}'),
    ("cookie", "vaf/harness/x.py", "token = websocket.cookies.get(NAME)"),
    ("header", "vaf/api/x_routes.py", 'token = auth.replace("Bearer ", "")'),
    ("header", "vaf/auth/x.py", 'ok = auth.lower().startswith("bearer ")'),
    ("header", "vaf/auth/x.py", 'ok = scheme.lower() == "bearer"'),
    ("decode", "vaf/harness/x.py", "claims = jwt.decode(token, secret)"),
    ("decode", "vaf/auth/crypto.py", "def other(t):\n    return jwt.decode(t, s)"),
    ("decode", "vaf/api/x_routes.py", "ok = second_factor_done(claims)"),
    ("decode", "vaf/api/auth_routes.py", "def me(t):\n    return decode_token(t)"),
    ("identity", "vaf/api/x_routes.py",
     "def f(request):\n    state = request.state\n    return getattr(state, 'user', None)"),
    ("identity", "vaf/api/x_routes.py", "def f(request):\n    s = request.state\n    return s.user"),
    ("identity", "vaf/api/x_routes.py", 'who = request.scope["state"]["user"]'),
    ("identity", "vaf/api/x_routes.py", 'who = request.scope.get("state").get("user")'),
    ("header", "vaf/api/x_routes.py", 'token = str(request.headers.get("Authorization") or "")[7:]'),
    ("header", "vaf/api/x_routes.py", 'token = request.headers["authorization"].split()[-1]'),
    ("header", "vaf/harness/x.py", 'ok = name == b"authorization"'),
    ("header", "vaf/api/x_routes.py", "def f(authorization=None):\n    pass"),
    ("decode", "vaf/harness/x.py", "from jwt import decode"),
    ("decode", "vaf/harness/x.py", "from jwt import decode as look"),
    ("decode", "vaf/harness/x.py", "import jwt as j\nclaims = j.decode(token, secret)"),
    ("decode", "vaf/harness/x.py", "from vaf.auth.crypto import decode_token as d\nclaims = d(token)"),
    ("fallback", "vaf/harness/web_server.py",
     "from vaf.core.config import get_local_admin_scope_id as _glas\n"
     "s = str(manager.get_connection_user(websocket) or _glas())"),
    ("fallback", "vaf/api/x_routes.py", 'name = user.get("name") or "admin"'),
    ("fallback", "vaf/api/x_routes.py", 'name = who if who else "admin"'),
    ("fallback", "vaf/api/x_routes.py", 'name = user.get("username", "admin")'),
    ("fallback", "vaf/api/x_routes.py", 'name = user.get("username", "user")'),
    ("fallback", "vaf/api/x_routes.py", 'name = user.get("username") or "admin"'),
    ("fallback", "vaf/harness/web_server.py", 'n = manager.get_connection_username(ws) or "admin"'),
    ("fallback", "vaf/harness/web_server.py", "s = str(manager.get_connection_user(ws) or get_local_admin_scope_id())"),
    ("fallback", "vaf/memory/routes.py", 's = user["user_scope_id"] or get_local_admin_scope_id()'),
    ("fallback", "vaf/core/thinking_mode.py",
     'n = getattr(agent, "_current_username", None) or get_local_admin_username()'),
    ("fallback", "vaf/tools/agent_workflow_builder.py", 'n = getattr(agent, "_current_username", None) or "admin"'),
])
def test_the_guard_finds_what_it_is_for(rule, rel, code):
    assert [r for r, _ in findings(code, rel)] == [rule]


def test_the_guard_leaves_words_alone():
    code = '''def f(request):
    """reads request.state.user and the vaf_token cookie"""
    # request.state.user, jwt.decode(token)
    return {"Authorization": f"Bearer {key}"}'''
    assert findings(code, "vaf/api/x_routes.py") == []
