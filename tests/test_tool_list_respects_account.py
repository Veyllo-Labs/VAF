# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What a user is OFFERED must match what they may run.

The account allowlist was enforced at dispatch and nowhere else, so a user whose
admin had taken away `coding_agent` still saw it in the '/' suggestions - and in
the sub-agent hotbar built on the same list - and only learned it was refused
after invoking it. A menu that lists what it will then refuse is worse than a
short menu: it advertises a capability the account does not have.

The read side of the allowlist is a framework primitive (`account_allows_tool`)
rather than a filter each surface rebuilds, because the EXEMPTIONS are part of
the answer: a scopeless caller and an admin are unrestricted. A lister that
consulted the resolver alone would strip an admin's own tools.
"""
import ast
import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.core import tool_dispatch as td

_REPO = Path(__file__).resolve().parents[1]
_SCOPE = "deadbeef-0000-0000-0000-000000000000"   # synthetic; never a real scope


@pytest.fixture
def resolver_slot():
    """Save/RESTORE the process-wide resolver - it outlives a test otherwise."""
    before = td.get_account_allowlist_resolver()
    yield
    td.set_account_allowlist_resolver(before)


# ── the primitive ─────────────────────────────────────────────────────────────

def test_a_restricted_account_is_only_offered_its_own_tools(resolver_slot):
    td.set_account_allowlist_resolver(lambda scope: {"read_file"})
    assert td.account_allows_tool("read_file", _SCOPE, "user") is True
    assert td.account_allows_tool("coding_agent", _SCOPE, "user") is False


def test_an_unregistered_resolver_restricts_nothing(resolver_slot):
    td.set_account_allowlist_resolver(None)
    assert td.account_allows_tool("coding_agent", _SCOPE, "user") is True


def test_the_exemptions_travel_with_the_answer(resolver_slot):
    # This is the reason the primitive exists rather than a per-surface filter.
    td.set_account_allowlist_resolver(lambda scope: frozenset())
    assert td.account_allows_tool("coding_agent", None, None) is True, \
        "a caller with no scope is the machine owner, never restricted"
    assert td.account_allows_tool("coding_agent", _SCOPE, "admin") is True, \
        "admins are never restricted"
    assert td.account_allows_tool("coding_agent", _SCOPE, "user") is False


def test_an_empty_answer_allows_nothing(resolver_slot):
    td.set_account_allowlist_resolver(lambda scope: [])
    assert td.account_allows_tool("read_file", _SCOPE, "user") is False


def test_a_raising_resolver_raises_through(resolver_slot):
    # Each caller owns its fail-closed: the funnel refuses the call, a lister
    # drops the entry. Swallowing it here would make both silently fail OPEN.
    def boom(scope):
        raise RuntimeError("backend down")
    td.set_account_allowlist_resolver(boom)
    with pytest.raises(RuntimeError):
        td.account_allows_tool("read_file", _SCOPE, "user")


def test_the_dispatcher_still_refuses_through_the_same_primitive(resolver_slot):
    """The enforcement is a CALLER of the primitive now, not a second copy: the funnel asks
    `account_refusal`, and that asks `account_allows_tool`."""
    src = (_REPO / "vaf" / "core" / "tool_dispatch.py").read_bytes().decode("utf-8")
    body = src.split("def _account_allowlist_blocks", 1)[1].split("\n    def ", 1)[0]
    assert "return account_refusal(" in body, "the funnel stopped using the shared answer"
    body += src.split("\ndef account_refusal", 1)[1].split("\ndef ", 1)[0]
    assert "account_allows_tool(" in body, "the refusal stopped using the shared answer"
    assert "resolve_account_allowlist(" not in body, \
        "the funnel grew its own copy of the lookup again"
    assert "policy_admin_flag(" not in body, \
        "the funnel grew its own copy of the exemptions again"


# ── every occasion on which a browser gets a tool list ────────────────────────

_ALICE = "ab12cd34-0000-4000-8000-00000000000a"
_BOB = "ab12cd34-0000-4000-8000-00000000000b"
_ROOT = "ab12cd34-0000-4000-8000-0000000000aa"
_ACCOUNTS = {"alice": (_ALICE, "user"), "bob": (_BOB, "user"), "root": (_ROOT, "admin")}
# What the auth store holds: ALICE may use two tools by name, BOB has no list (everything).
_PERMISSIONS = {_ALICE: {"tools": ["read_file", "alices_tool", "bobs_tool"]}, _BOB: {}, _ROOT: {}}
_OFFERED = {
    "alice": {"read_file", "alices_tool"},
    "bob": {"read_file", "write_file", "coding_agent", "bobs_tool"},
    "root": {"read_file", "write_file", "coding_agent", "opt_in_tool", "alices_tool", "bobs_tool"},
}


def _agent():
    def tool(**attrs):
        return SimpleNamespace(description="a tool", **attrs)
    return SimpleNamespace(tools={
        "read_file": tool(), "write_file": tool(), "coding_agent": tool(),
        "opt_in_tool": tool(account_opt_in=True), "alices_tool": tool(), "bobs_tool": tool()})


@pytest.fixture
def service(resolver_slot, monkeypatch, tmp_path):
    """VAF's own app on a free loopback port with three accounts, the harness's real
    permission lookup over a synthetic account row, and two custom tools, each shared with one
    account. Yields `(manager, connect)`; `connect(name)` returns a function that waits for that
    connection's next `tools_list` and gives its names."""
    import jwt
    import uvicorn
    from websockets.sync.client import connect as dial

    import vaf.auth.crypto as crypto
    import vaf.auth.permissions as permissions
    import vaf.auth.sessions as sessions
    import vaf.core.config as config
    import vaf.harness.web_server as web_server
    from door_harness import serving
    from server_app import shared_app
    from vaf.core import custom_tools_registry as registry

    async def _unknown(scope):
        return ("unknown", "")

    async def _live(*a, **k):
        return sessions.LIVE

    def _row(scope):
        # As the real one: a query on a loop of its own, impossible while a loop runs.
        asyncio.run(asyncio.sleep(0))
        return _PERMISSIONS[scope]

    monkeypatch.setattr(permissions, "account_standing_async", _unknown)
    monkeypatch.setattr(sessions, "session_standing_async", _live)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    monkeypatch.setattr(config, "get_local_admin_scope_id", lambda: _ROOT)
    monkeypatch.setattr(permissions, "_fetch_permissions_row", _row)
    monkeypatch.setattr(permissions, "_cache", {})
    td.set_account_allowlist_resolver(permissions.resolve_allowed_tools)
    monkeypatch.setattr(registry, "get_custom_tools_dir", lambda: tmp_path)
    registry.register_tool("alices_tool", "alices_tool.py", "admin", shared_with=[_ALICE])
    registry.register_tool("bobs_tool", "bobs_tool.py", "admin", shared_with=[_BOB])
    manager = web_server.manager
    monkeypatch.setattr(manager, "_server_loop", None)
    monkeypatch.setattr(manager, "agent_instance", _agent())
    opened = []

    server = uvicorn.Config(shared_app(), lifespan="off", log_level="error")
    with serving(server) as (port, _server):
        def connect(name):
            scope, role = _ACCOUNTS[name]
            token = jwt.encode({"sub": name, "user_scope_id": scope, "username": name,
                                "role": role, "type": "access", "is_2fa_verified": True},
                               "s" * 32, algorithm="HS256")
            ws = dial(f"ws://127.0.0.1:{port}/ws?token={token}", open_timeout=10, max_size=None)
            opened.append(ws)

            def next_list(send=None):
                if send:
                    ws.send(json.dumps(send))
                while True:
                    frame = json.loads(ws.recv(timeout=20))
                    if frame.get("type") == "tools_list":
                        assert "error" not in frame, frame
                        return {entry["name"]: entry for entry in frame["tools"]}
            next_list.ws = ws
            return next_list
        try:
            yield manager, connect
        finally:
            for ws in opened:
                ws.close()


def _no_more_lists(next_list):
    """The connection gets no further `tools_list`: a command answered after everything sent
    so far comes back without one before it."""
    next_list.ws.send(json.dumps({"type": "get_trusted_sources"}))
    while True:
        kind = json.loads(next_list.ws.recv(timeout=20)).get("type")
        assert kind != "tools_list", "a second tool list was pushed"
        if kind == "trusted_sources_list":
            return


def test_each_account_is_sent_its_own_list_on_every_occasion(service):
    """On connect, in answer to `get_tools` and after a tool change, on one real server: no
    custom tool shared with others, nothing outside the account's list, also when the
    account's permissions are not cached yet. Each entry says what was learned of the tool
    (`learned_state`). MUTATIONS: skip the visibility check; call the builder without
    `to_thread` (the cold cache then answers "unrestricted"); drop `_attach_learned_states` -
    red."""
    from vaf.auth import permissions
    from vaf.harness import web_server
    manager, connect = service
    lists = {}
    for name, offered in _OFFERED.items():
        permissions._cache.clear()
        lists[name] = connect(name)
        got = lists[name]()
        assert set(got) == offered, f"{name} on connect"
        assert all(e["can_manage"] is (name == "root") for e in got.values()), name
        assert all("learned_state" in e for e in got.values()), name
    for name, offered in _OFFERED.items():
        permissions._cache.clear()
        assert set(lists[name]({"type": "get_tools"})) == offered, f"{name} asked"
        # The next account's question must not be answered with this one's list.
    permissions._cache.clear()
    asyncio.run_coroutine_threadsafe(web_server._broadcast_tools_update(manager),
                                     manager._server_loop).result(20)
    for name, offered in _OFFERED.items():
        got = lists[name]()
        assert set(got) == offered, f"{name} after a tool change"
        for tool in ("alices_tool", "bobs_tool"):
            if tool in got:
                assert got[tool]["is_custom"] is True and got[tool]["shared_with"]


def test_a_connection_from_before_the_agent_gets_its_list_when_it_is_ready(service,
                                                                           monkeypatch):
    """Without an agent the tool modules answer, under the same account question. The agent's
    arrival sends each connection its own list once, and nothing else is pushed. MUTATIONS:
    register the agent without `_broadcast_tools_update`; push a list from `register_agent`
    again - red."""
    from vaf.auth import permissions
    from vaf.harness import web_server
    manager, connect = service
    monkeypatch.setattr(web_server, "_scan_tool_modules", lambda: [
        {"name": n, "description": "", "category": "general", "account_opt_in": n == "opt_in_tool"}
        for n in ("read_file", "write_file", "opt_in_tool")])
    agent, manager.agent_instance = manager.agent_instance, None
    lists = {}
    for name, offered in (("alice", {"read_file"}), ("bob", {"read_file", "write_file"}),
                          ("root", {"read_file", "write_file", "opt_in_tool"})):
        permissions._cache.clear()
        lists[name] = connect(name)
        assert set(lists[name]()) == offered, f"{name} before the agent"
    permissions._cache.clear()
    web_server._agent_ready(agent)
    for name, offered in _OFFERED.items():
        assert set(lists[name]()) == offered, f"{name} when the agent is ready"
    manager.register_agent(agent)
    manager.set_server_loop(manager._server_loop)
    for next_list in lists.values():
        _no_more_lists(next_list)


@pytest.mark.parametrize("change", ["the agent became ready", "a tool was no longer shared"])
def test_an_older_list_never_arrives_after_a_newer_one(monkeypatch, change):
    """The tools change while a connection's list is being built, with a new agent or on the
    same one. The new list goes out at once, and the older build is not sent after it.
    MUTATION: drop the comparison after the thread - red, for both changes."""
    from vaf.harness import web_server
    tools = {"now": "old"}
    building, finish = threading.Event(), threading.Event()
    sent = []

    async def send_json(frame):
        sent.append([tool["name"] for tool in frame["tools"]])

    ws = SimpleNamespace(send_json=send_json)
    manager = SimpleNamespace(agent_instance=None, active_connections=[ws],
                              get_connection_user=lambda ws: _BOB,
                              get_connection_user_role=lambda ws: "user")

    def build(agent, scope, role):
        names = [{"name": agent or tools["now"]}]
        if not building.is_set():           # the first build: held until the change is out
            building.set()
            assert finish.wait(10)
        return names

    async def go():
        first = asyncio.create_task(web_server._send_tools_list(manager, ws))
        assert await asyncio.to_thread(building.wait, 10)
        if change == "the agent became ready":
            manager.agent_instance = "new"
        else:
            tools["now"] = "new"
        await web_server._broadcast_tools_update(manager)
        assert sent == [["new"]]
        finish.set()
        await first

    monkeypatch.setattr(web_server, "_tools_list_for", build)
    asyncio.run(go())
    assert sent == [["new"], ["new"]]


def test_a_connection_without_an_account_yet_is_passed_over(monkeypatch):
    """Between the accept and the identity a connection has no account, and no account reads as
    unrestricted. A broken connection does not cost the others theirs. MUTATION: drop the
    question in `_broadcast_tools_update` - red."""
    from vaf.harness import web_server
    sent = []

    def sock(name):
        async def send_json(frame):
            if name == "broken":
                raise RuntimeError("gone")
            sent.append(name)
        return SimpleNamespace(name=name, send_json=send_json)

    manager = SimpleNamespace(
        agent_instance=None, active_connections=[sock("new"), sock("broken"), sock("bob")],
        get_connection_user=lambda ws: None if ws.name == "new" else _BOB,
        get_connection_user_role=lambda ws: None if ws.name == "new" else "user")
    monkeypatch.setattr(web_server, "_tools_list_for", lambda agent, scope, role: [])
    asyncio.run(web_server._broadcast_tools_update(manager))
    assert sent == ["bob"]


def test_a_connection_cancelled_while_its_list_is_built_is_forgotten(monkeypatch):
    """A client that leaves during the first frames: the server cancels the handler, and the
    connection must not stay in the list, nor among the tracked ones. MUTATIONS: drop the
    `CancelledError` branch of `websocket_endpoint`, or its `unregister_connection` - red."""
    import jwt
    from starlette.testclient import TestClient

    import vaf.auth.crypto as crypto
    from server_app import shared_app
    from vaf.harness import web_server
    from vaf.network.connection_tracker import get_tracker
    building = threading.Event()
    left = threading.Event()

    def build(agent, scope, role):
        building.set()
        left.wait(5)
        return []
    monkeypatch.setattr(web_server, "_tools_list_for", build)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "7", "user_scope_id": _BOB, "username": "bob", "role": "user"},
                       "s" * 32, algorithm="HS256")
    before = list(web_server.manager.active_connections)
    tracked = len(get_tracker().get_active_connections())
    client = TestClient(shared_app(), client=("127.0.0.1", 40000))
    with client.websocket_connect(f"/ws?token={token}") as ws:
        ws.receive_json()
        assert building.wait(10)
        # The client goes while the thread is still at work.
        threading.Timer(0.5, left.set).start()
    left.wait(5)
    assert web_server.manager.active_connections == before
    assert len(get_tracker().get_active_connections()) == tracked


@pytest.mark.parametrize("at, gone", [("state_full", asyncio.CancelledError),
                                      ("state_full", RuntimeError),
                                      ("model_state", asyncio.CancelledError)])
def test_a_connection_that_ends_during_the_handshake_is_forgotten(monkeypatch, at, gone):
    """The connection joins the list with its first frames, before the part of the handler that
    cleans up at the end: one that ends in between leaves neither itself nor its account behind.
    MUTATIONS: drop the cleanup; catch `Exception` alone - red."""
    import jwt
    from starlette.datastructures import Address, Headers, QueryParams

    import vaf.auth.crypto as crypto
    from vaf.harness import web_server
    from vaf.network.connection_tracker import get_tracker

    class _Leaving:
        client = Address("127.0.0.1", 40000)
        headers, query_params, cookies = Headers({}), QueryParams(""), {}
        url = SimpleNamespace(scheme="ws", path="/ws", hostname="127.0.0.1")
        scope: dict = {}

        async def accept(self, *a, **k):
            pass

        async def close(self, *a, **k):
            pytest.fail("refused before the handshake")

        async def send_text(self, text):
            if json.loads(text)["type"] == at:
                joined.append(self in manager.active_connections)
                raise gone()

        async def send_json(self, frame):
            await self.send_text(json.dumps(frame))

    manager = web_server.manager
    monkeypatch.setattr(manager, "_server_loop", None)
    monkeypatch.setattr(crypto, "get_jwt_secret", lambda: "s" * 32)
    token = jwt.encode({"type": "access", "is_2fa_verified": True,
                        "sub": "7", "user_scope_id": _BOB, "username": "bob", "role": "user"},
                       "s" * 32, algorithm="HS256")
    joined = []
    before = (list(manager.active_connections), dict(manager.connection_users),
              len(get_tracker().get_active_connections()))
    with pytest.raises(gone):
        asyncio.run(web_server.websocket_endpoint(_Leaving(), token=token))
    assert (manager.active_connections, manager.connection_users,
            len(get_tracker().get_active_connections())) == before
    assert joined == [True]


class _Sockets:
    """A manager with one recording connection per account."""

    def __init__(self, agent, **accounts):
        self.agent_instance = agent
        self.frames = {name: [] for name in accounts}
        self._who = {}
        for name, who in accounts.items():
            async def send_json(frame, name=name):
                self.frames[name].append({tool["name"] for tool in frame["tools"]})
            self._who[name] = (SimpleNamespace(send_json=send_json), *who)
        self.active_connections = [ws for ws, _, _ in self._who.values()]

    def _of(self, ws):
        return next(who for who in self._who.values() if who[0] is ws)

    def get_connection_user(self, ws):
        return self._of(ws)[1]

    def get_connection_user_role(self, ws):
        return self._of(ws)[2]


@pytest.fixture
def listing(monkeypatch, tmp_path):
    """The real sender over the real permission lookup, with a store that can be down; the
    later try comes after 0.02 s instead of the pause of the outage memory."""
    from account_store import install
    from vaf.auth import permissions
    from vaf.core import custom_tools_registry as registry
    from vaf.harness import web_server
    monkeypatch.setattr(registry, "get_custom_tools_dir", lambda: tmp_path)
    monkeypatch.setattr(web_server, "_scan_tool_modules", lambda: [{"name": "read_file"}])
    monkeypatch.setattr(web_server, "_tools_retry", None)
    waited = []
    sleep = asyncio.sleep

    async def soon(seconds):
        waited.append(seconds)
        while store.hold:
            await sleep(0.005)
        permissions._store_down.forget()        # the pause is over
        await sleep(0.02)
    monkeypatch.setattr(web_server, "asyncio", SimpleNamespace(
        **{name: getattr(asyncio, name) for name in ("to_thread", "create_task", "get_running_loop")},
        sleep=soon))
    store = install(monkeypatch)
    store.waited, store.hold = waited, False
    return store


def test_the_listing_fails_closed(listing):
    """Permissions that cannot be read must not turn a restricted account into a full menu,
    with an agent or without one. MUTATION: answer True in the `except` of `allowed` - red."""
    from vaf.harness import web_server
    listing.down = True

    async def go(agent):
        sockets = _Sockets(agent, alice=(_ALICE, "user"), root=(_ROOT, "admin"))
        for ws in sockets.active_connections:
            await web_server._send_tools_list(sockets, ws)
        return sockets.frames

    for agent in (_agent(), None):
        frames = asyncio.run(go(agent))
        assert frames["alice"] == [set()]
        assert frames["root"][0], "an admin is never restricted"


def test_the_list_follows_when_the_store_answers(listing):
    """Two members connect while the store is down: each gets an empty list, and once the
    store answers its own, without asking. MUTATIONS: drop `_send_tools_again_later` from
    `_send_tools_list`; start one task per failed list - red."""
    import timing
    from vaf.auth import permissions
    from vaf.harness import web_server
    listing.permissions[_ALICE] = {"tools": ["read_file"]}
    listing.permissions[_BOB] = {"tools": ["write_file", "coding_agent"]}
    listing.down = listing.hold = True

    async def until(condition):
        assert await timing.async_wait_until(condition)

    async def go():
        sockets = _Sockets(_agent(), alice=(_ALICE, "user"), bob=(_BOB, "user"))
        for ws in sockets.active_connections:
            await web_server._send_tools_list(sockets, ws)
        await until(lambda: listing.waited)
        await timing.settle_async(0.05)
        assert len(listing.waited) == 1, "one try for all of them"
        listing.hold = False
        # Still down at the next try: empty again, and one more try follows.
        await until(lambda: len(listing.waited) >= 2)
        assert all(frame == set() for got in sockets.frames.values() for frame in got)
        listing.down = False
        await until(lambda: all(got[-1] for got in sockets.frames.values()))
        tries = len(listing.waited)
        await timing.settle_async(0.1)
        assert web_server._tools_retry is None and len(listing.waited) == tries
        assert all(len(got) == tries + 1 for got in sockets.frames.values())
        return sockets.frames

    frames = asyncio.run(go())
    assert frames["alice"][-1] == {"read_file"}
    assert frames["bob"][-1] == {"write_file", "coding_agent"}
    assert set(listing.waited) == {permissions._STORE_DOWN_S + 1.0}


def test_the_loop_goes_on_while_a_slow_store_answers(listing):
    """One account's list waits for the store; every other connection is served meanwhile.
    MUTATION: build the list on the loop (`_tools_list_for` without `to_thread`) - red."""
    from vaf.harness import web_server
    listing.permissions[_ALICE] = {"tools": ["read_file"]}
    listing.delay = 0.5

    async def go():
        sockets = _Sockets(_agent(), alice=(_ALICE, "user"))
        [ws] = sockets.active_connections
        sending = asyncio.create_task(web_server._send_tools_list(sockets, ws))
        served = 0
        while not sending.done():
            await asyncio.sleep(0.01)
            served += 1
        await sending
        return served, sockets.frames["alice"]

    served, frames = asyncio.run(go())
    assert served > 10, "the loop stood still while the store was asked"
    assert frames == [{"read_file"}]


def test_one_place_sends_a_filled_tools_list():
    """`_send_tools_list` is the only sender; the one other frame of the type is the error
    answer, whose list is empty. A second sender is a second filter to forget.
    MUTATION: push a list from `register_agent` again - red."""
    frames = []
    for path in sorted((_REPO / "vaf").rglob("*.py")):
        source = path.read_bytes()
        if b"tools_list" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Dict):
                keys = {k.value: v for k, v in zip(node.keys, node.values)
                        if isinstance(k, ast.Constant)}
                if getattr(keys.get("type"), "value", None) == "tools_list":
                    frames.append((path.name, ast.unparse(keys["tools"])))
    assert sorted(frames) == [("web_server.py", "[]"), ("web_server.py", "tools_list")]
