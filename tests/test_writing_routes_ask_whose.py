# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Every HTTP route and WebSocket command that may write asks who is calling: it is an
administrator's, or it reads the account it acts for, or it has a reviewed entry here that says why
neither is needed. A new one with none of the three fails.

Found by program: the server's own router and every row of `ROUTER_TABLE`; for the socket, the
branches of `websocket_endpoint`, held against the list the wire contract extracts.

NAMED BOUNDARIES. That a route reads the account proves that it asks, not that everything it writes
is that account's. A name counts wherever it stands in the handler or in a helper of its module; a
helper in another module is not followed. A GET route and a `get_*` command count as reading."""
import ast
import importlib
import sys
from pathlib import Path

from vaf.harness import web_server as ws

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import wire_contract  # noqa: E402

ADMIN = {"require_admin", "_require_admin_caller"}
ACCOUNT = {"request_account", "caller_is_admin", "is_admin_identity", "get_current_user",
           "get_current_user_or_local_admin", "get_current_vaf_user", "session_access_allowed",
           "get_current_user_scope", "get_current_username", "get_current_scope_id",
           "_caller_account", "_current_user"}
WS_ASKS = {"connection_is_admin", "is_admin_identity", "get_connection_user",
           "get_connection_username", "_caller_username", "_ws_session_owner_ok"}

ROUTES = {
    "/api/heartbeat": "only says that a client is there; keeps the server awake",
    "/api/tts/synthesize": "gives back the sound of the text it was sent and stores nothing",
    "/api/security/csp-report": "a browser reports a blocked page part, without a sign-in",
    # Who comes with a ticket or a seat is no account of this installation.
    "/api/browser-vnc/t/{ticket}/websockify": "the ticket names the one browser it opens",
    "/api/a2a/rooms/{room_id}/file": "the seat names the peer and the room it may write into",
    "/ws/a2a/{room_id}": "an invitation or a token is judged before the first frame",
    "/api/app-link": "the paired device proves its key, which names its account",
    # Before there is a sign-in, or about the sign-in itself.
    "/api/auth/bootstrap": "creates the first administrator, refused once there is one",
    "/api/auth/setup-code": "checks the first run's code, refused once there is an administrator",
    "/api/auth/test-veyllo-key": "first run only, refused once there is an administrator",
    "/api/auth/login": "the name and the password are the account",
    "/api/auth/setup-2fa": "the token of the sign-in step names the account",
    "/api/auth/verify-2fa": "the token of the sign-in step names the account",
    "/api/auth/logout": "ends the session of the token it is given",
}

COMMANDS = {
    "contact_reply_decision": "finds nothing: no code stores a pending reply (tested below)",
}
# The list of trusted sources, one for the installation. Its own test holds its check
# (tests/test_trusted_sources_admin_only.py).
TRUSTED_SOURCES = {"add_trusted_source", "remove_trusted_source", "create_trusted_category", "delete_trusted_category"}


def _names_here(node) -> set:
    return {getattr(node, field) for kind, field in ((ast.Name, "id"), (ast.Attribute, "attr"), (ast.alias, "name"))
            if isinstance(node, kind)}


def _names(node) -> set:
    return set().union(*map(_names_here, ast.walk(node)))


def _reached(tree, start: str) -> set:
    """The names in a function and in the functions of its module it leads to."""
    functions = {n.name: _names(n) for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    seen, todo, names = set(), [start], set()
    while todo:
        name = todo.pop()
        if name in seen or name not in functions:
            continue
        seen.add(name)
        names |= functions[name]
        todo += functions[name] & functions.keys()
    return names


def _dependencies(dependant) -> set:
    out = {getattr(dependant.call, "__name__", "")}
    for inner in dependant.dependencies:
        out |= _dependencies(inner)
    return out


def _routers():
    yield ws.router, ""
    for row in ws.ROUTER_TABLE:
        yield getattr(importlib.import_module(row.module), row.attr), (row.mount or {}).get("prefix", "")


def _asks(route, trees={}) -> bool:  # noqa: B006 - a cache of parsed modules
    module = route.endpoint.__module__
    if module not in trees:
        trees[module] = ast.parse(Path(importlib.import_module(module).__file__).read_bytes())
    depends = _dependencies(route.dependant) - {route.endpoint.__name__}
    return bool((depends | _reached(trees[module], route.endpoint.__name__)) & (ADMIN | ACCOUNT))


def _unasked_routes(routers) -> tuple:
    open_, count = set(), 0
    for router, prefix in routers:
        for route in router.routes:
            methods = getattr(route, "methods", None) or {"WS"}
            if methods <= {"GET", "HEAD", "OPTIONS"}:
                continue
            count += 1
            if not _asks(route):
                open_.add(prefix + route.path)
    return open_, count


def test_every_writing_route_asks_who_is_calling():
    """MUTATIONS: take the check off one route; add a route without one - each red."""
    open_, count = _unasked_routes(_routers())
    assert count > 150, "the routes were not found"
    assert open_ == set(ROUTES), "a route that asks nobody, or an entry that is no longer needed"
    assert all(len(why) > 20 for why in ROUTES.values())


def _comparisons(test, constants) -> set:
    """The command names a branch's condition compares `type` with, constants of the module too."""
    out = set()
    for n in ast.walk(test):
        if isinstance(n, ast.Compare) and isinstance(n.left, ast.Name) and n.left.id == "type" \
                and isinstance(n.ops[0], (ast.Eq, ast.In)):
            for c in n.comparators:
                node = constants.get(c.id, c) if isinstance(c, ast.Name) else c
                out |= {k.value for k in ast.walk(node) if isinstance(k, ast.Constant) and isinstance(k.value, str)}
    return out


def _own_names(name, statements, constants) -> set:
    """The names in a branch, without the inner branches that are other commands' alone."""
    out, todo = set(), list(statements)
    while todo:
        node = todo.pop()
        if isinstance(node, ast.If):
            inner = _comparisons(node.test, constants)
            if inner and name not in inner:
                todo += node.orelse
                continue
        out |= _names_here(node)
        todo += ast.iter_child_nodes(node)
    return out


def _unasked_commands(source: bytes) -> tuple:
    tree = ast.parse(source)
    constants = {t.id: n.value for n in tree.body if isinstance(n, ast.Assign)
                 for t in n.targets if isinstance(t, ast.Name)}
    handler, = [n for n in tree.body if getattr(n, "name", "") == "websocket_endpoint"]
    asks = {}
    for branch in ast.walk(handler):
        if not isinstance(branch, ast.If):
            continue
        for name in _comparisons(branch.test, constants):
            # The condition counts: a check may stand in it, in front of the branch that writes.
            asks.setdefault(name, set()).update(_own_names(name, [branch.test, *branch.body], constants))
    return {n for n, names in asks.items() if not names & WS_ASKS and not n.startswith("get_")}, set(asks)


def test_every_writing_command_asks_who_is_calling():
    """MUTATIONS: take the check off one command; add a branch without one - each red."""
    open_, found = _unasked_commands(Path(ws.__file__).read_bytes())
    assert set(wire_contract.extract_client_to_server()) <= found, "a command was not found"
    assert open_ - TRUSTED_SOURCES == set(COMMANDS), \
        "a command that asks nobody, or an entry that is no longer needed"
    assert all(len(why) > 20 for why in COMMANDS.values())


def test_no_pending_reply_is_stored():
    """What the entry of `contact_reply_decision` says. Whoever stores one must store its account
    and have the command ask for it. MUTATION: call `store_pending` somewhere - red."""
    vaf = Path(ws.__file__).resolve().parents[1]
    callers = [str(p) for p in vaf.rglob("*.py") if "store_pending(" in p.read_text(encoding="utf-8")
               and p.name != "contact_reply_pending.py"]
    assert callers == []


def test_the_guard_sees_an_unguarded_route_and_command():
    from fastapi import APIRouter
    router = APIRouter()

    @router.post("/new")
    async def test_new_route():
        return {}

    assert _unasked_routes([(router, "/api")])[0] == {"/api/new"}
    source = Path(ws.__file__).read_bytes()
    line = b'                elif type == "stop_speech":'
    assert source.count(line) == 1
    more = source.replace(line, b'                elif type == "brand_new":\n                    pass\n' + line)
    assert "brand_new" in _unasked_commands(more)[0]
