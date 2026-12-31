# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A permission that cannot be read is not a yes (vaf/auth/permissions.py).

What an administrator took away from an account holds while the account store cannot be asked:
the account's tools and workflows are refused, with a text that says why, until the store
answers. The machine owner and administrators are exempt before the store is asked, so an
outage never stops them. The store is a fake; the lookup, its cache, its outage memory, the
resolvers and every gate are the real ones."""
import asyncio
import json
import random
import threading
import uuid

import pytest

from account_store import install
from timing import wait_until
from vaf.auth import permissions
from vaf.core.tool_dispatch import ToolCaller

MEMBER = "ab12cd34-0000-4000-8000-000000000001"
SECOND_ADMIN = "ab12cd34-0000-4000-8000-000000000002"
OWNER = "ab12cd34-0000-4000-8000-0000000000aa"
UNREADABLE = "could not be read just now"


@pytest.fixture
def store(monkeypatch):
    import vaf.core.config as config
    monkeypatch.setattr(config, "get_local_admin_scope_id", lambda: OWNER)
    monkeypatch.delenv("VAF_ALLOWED_TOOLS", raising=False)
    yield install(monkeypatch)
    # A lookup nobody waits for any more ends before the fake store is gone; after that it
    # would go on over the real one.
    assert wait_until(lambda: not [t for t in threading.enumerate() if t.name == "AuthStoreLookup"])


class _Probe:
    description = "records calls"
    permission_level = "read"
    parameters = {"type": "object", "properties": {}}
    identity_kwargs = ()

    def __init__(self, name="probe", opt_in=False):
        self.name, self.account_opt_in, self.ran = name, opt_in, 0

    def run(self, **kwargs):
        self.ran += 1
        return "RAN"


def _tool(scope, role):
    probe = _Probe()
    return ToolCaller({"probe": probe}, user_scope_id=scope, user_role=role).execute("probe", {}), probe.ran


def _workflow(scope, role):
    from vaf.workflows.engine import WorkflowEngine, WorkflowStep
    probe = _Probe()
    engine = WorkflowEngine({"probe": probe}, user_scope_id=scope, user_role=role)
    engine._template_id = "daily_report"
    result = engine.execute([WorkflowStep(tool="probe", input_template="x", output_name="o")], {})
    return str(result.final_output if result.success else result.error), probe.ran


def _mcp(scope, role):
    from unittest.mock import patch

    from vaf.core import mcp_registry
    from vaf.tools.mcp_client import MCPClientTool
    reached = []
    with patch.object(mcp_registry, "registered_server", lambda name: ("stub", {"tools": {}})), \
            patch.object(mcp_registry, "tool_permission", lambda cfg, tool: "read"), \
            patch.object(mcp_registry, "call_registered_tool",
                         lambda *a, **k: reached.append(a) or "RAN"):
        out = MCPClientTool().run(server="stub", tool_name="echo", arguments={},
                                  user_scope_id=scope, user_role=role)
    return out, len(reached)


def _coder(scope, role):
    from vaf.tools.coder import _caller_allowed_tools
    try:
        return ("RAN", 1) if _caller_allowed_tools(scope, role) is None else ("restricted", 0)
    except permissions.PermissionsUnreadable as exc:
        return str(exc), 0      # run() asks this before it starts anything


_LANES = pytest.mark.parametrize("lane", [_tool, _workflow, _mcp, _coder])


@_LANES
def test_an_account_is_refused_while_its_permissions_cannot_be_read(store, lane):
    """MUTATION: answer None in the `except` of `_resolve_cached` - red for every lane."""
    store.down = True
    out, ran = lane(MEMBER, "user")
    assert ran == 0 and UNREADABLE in out, out
    assert store.calls == 1


@_LANES
@pytest.mark.parametrize("scope, role", [(None, None), (OWNER, None), (SECOND_ADMIN, "admin")])
def test_the_owner_and_the_administrators_work_on(store, lane, scope, role):
    """MUTATION: drop the `policy_admin_flag` exemption of one gate - red."""
    store.down = True
    out, ran = lane(scope, role)
    assert (out, ran) == ("RAN", 1)
    assert store.calls == 0, "the store was asked about somebody it does not restrict"


# ── on a running event loop ──────────────────────────────────────────────────

def _on_a_loop(fn):
    async def _call():
        return fn()
    return asyncio.run(_call())


def test_on_a_running_loop_the_account_gets_its_real_answer(store):
    """The caller holds a running event loop and nothing is cached. MUTATION: answer None
    while a loop runs - the refused tool runs, and the opt-in tool is refused."""
    store.permissions[MEMBER] = {"tools": ["allowed", "opt_in"]}
    tools = {"allowed": _Probe("allowed"), "refused": _Probe("refused"),
             "opt_in": _Probe("opt_in", opt_in=True)}
    out = {}
    for name in tools:
        permissions._cache.clear()
        out[name] = _on_a_loop(lambda: ToolCaller(tools, user_scope_id=MEMBER, user_role="user")
                               .execute(name, {}))
    assert out["allowed"] == out["opt_in"] == "RAN"
    assert "not enabled for your account" in out["refused"] and tools["refused"].ran == 0


def test_a_slow_store_refuses_the_call_and_is_not_an_outage(store, monkeypatch):
    """MUTATION: count the timeout as an outage (`_store_down.failed` before the raise) - red."""
    store.permissions[MEMBER] = {"tools": ["probe"]}
    store.delay = 0.6
    monkeypatch.setattr(permissions, "_DIRECTORY_JOIN_S", 0.1)
    out, ran = _on_a_loop(lambda: _tool(MEMBER, "user"))
    assert ran == 0 and UNREADABLE in out, out
    assert not permissions._store_down.is_down(permissions._store_url())
    store.delay = 0.0
    assert _on_a_loop(lambda: _tool(MEMBER, "user")) == ("RAN", 1)


# ── what is kept ─────────────────────────────────────────────────────────────

@pytest.fixture
def clock(monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(permissions.time, "monotonic", lambda: now["t"])
    return now


def test_the_first_question_after_the_outage_gets_the_real_answer(store, clock):
    """MUTATION: write the failure into the cache as an answer - red."""
    store.permissions[MEMBER] = {"tools": ["probe"], "workflows": ["daily_report"]}
    store.down = True
    for resolve in (permissions.resolve_allowed_tools, permissions.resolve_allowed_workflows):
        with pytest.raises(permissions.PermissionsUnreadable, match=UNREADABLE):
            resolve(MEMBER)
    store.down = False
    clock["t"] += permissions._STORE_DOWN_S + 0.1
    assert permissions.resolve_allowed_tools(MEMBER) == frozenset({"probe"})
    assert permissions.resolve_allowed_workflows(MEMBER) == frozenset({"daily_report"})


def test_a_known_answer_counts_for_its_ten_seconds_and_no_longer(store, clock):
    """MUTATION: hand out the old hit when the lookup fails - red."""
    assert permissions._TTL_SECONDS == 10.0
    store.permissions[MEMBER] = {"tools": ["probe"]}
    assert permissions.resolve_allowed_tools(MEMBER) == frozenset({"probe"})
    store.down = True
    clock["t"] += 9.9
    assert permissions.resolve_allowed_tools(MEMBER) == frozenset({"probe"})
    clock["t"] += 0.2
    with pytest.raises(permissions.PermissionsUnreadable):
        permissions.resolve_allowed_tools(MEMBER)


def test_a_scope_no_account_can_have_is_no_outage(store):
    """The store's column holds UUIDs, so any other text is an error there. It must not count
    as an outage, which refuses every account. MUTATION: ask the store for it - red."""
    assert permissions.resolve_allowed_tools("scope_ab12cd34") == frozenset()
    assert store.calls == 0


# ── the hands-off switch ─────────────────────────────────────────────────────

def test_the_hands_off_switch_is_off_while_it_cannot_be_read(store):
    """MUTATION: let `PermissionsUnreadable` through, or answer True for it - red."""
    store.permissions[MEMBER] = {"confirmation_bypass": True}
    assert permissions.resolve_confirmation_bypass(MEMBER) is True
    permissions.invalidate_permissions_cache()
    store.down = True
    assert permissions.resolve_confirmation_bypass(MEMBER) is False


# ── any stored value, any order ──────────────────────────────────────────────

_DRAWS = 500            # outside the suite: 100 000


def _random_json(rng, depth=0):
    leaves = [None, True, False, 0, 7, 1.5, "", " ", "web_search", "!none", " !none ", "read_file"]
    kind = rng.random()
    if depth > 3 or kind < 0.55:
        return rng.choice(leaves)
    if kind < 0.85:
        return [_random_json(rng, depth + 1) for _ in range(rng.randrange(4))]
    return {rng.choice(["tools", "workflows", "x"]): _random_json(rng, depth + 1)
            for _ in range(rng.randrange(3))}


def check_stored_values(draws, seed=258):
    rng = random.Random(seed)
    unrestricted = 0
    for _ in range(draws):
        value = _random_json(rng)
        perms = value if rng.random() < 0.3 else {"tools": value}
        got = permissions._entries_from_permissions(perms, "tools")
        no_limit = perms is None or (isinstance(perms, dict) and (
            perms.get("tools") is None or perms.get("tools") == []))
        assert (got is None) is no_limit, json.dumps(perms)
        unrestricted += no_limit
        if got is not None:
            names = perms["tools"] if isinstance(perms, dict) and isinstance(perms["tools"], list) else []
            expected = {n for n in names if isinstance(n, str) and n.strip() not in ("", "!none")}
            assert got == expected, json.dumps(perms)
    assert 0 < unrestricted < draws


def test_only_an_absent_or_empty_list_means_no_limit():
    """MUTATION: read a value that is no list as None - red."""
    check_stored_values(_DRAWS)


def check_resolver_under_load(store, rounds, seed=258):
    """Three threads and an event loop ask while the store goes up and down. Returns the
    wrong answers, and how many asked in vain and how many got the real list."""
    rng = random.Random(seed)
    wrong, refused, answered = [], [], []

    def ask():
        try:
            got = permissions.resolve_allowed_tools(MEMBER)
        except permissions.PermissionsUnreadable:
            refused.append(1)
            return
        answered.append(1)
        if got != frozenset({"probe"}):
            wrong.append(got)

    store.permissions[MEMBER] = {"tools": ["probe"]}
    for _ in range(rounds):
        store.down = rng.random() < 0.5
        permissions.invalidate_permissions_cache()
        threads = [threading.Thread(target=ask) for _ in range(3)]
        threads.append(threading.Thread(target=_on_a_loop, args=(ask,)))
        for t in threads:
            t.start()
        store.down = rng.random() < 0.5
        for t in threads:
            t.join()
    return wrong, len(refused), len(answered)


def test_a_restricted_account_never_reads_as_unrestricted(store):
    """MUTATION: answer None for a failed lookup, or while a loop runs - red."""
    wrong, refused, answered = check_resolver_under_load(store, 100)     # outside: 2000
    assert wrong == [] and refused and answered, (wrong, refused, answered)


def test_the_real_lookup_reads_an_account_of_another_store(monkeypatch):
    """The accounts of the test server for interface builders live in SQLite, which takes a
    UUID column's value as a UUID only. MUTATION: ask for the scope as text - red, and every
    tool of that server is refused."""
    from sqlalchemy.orm import Session

    from auth_harness import accounts_in_memory
    from vaf.auth import account_seal, database
    from vaf.auth.models import LocalUser
    engine, in_memory = accounts_in_memory()
    with Session(engine) as session:
        session.add(LocalUser(username="alice", password_hash="x", role="user", is_active=True,
                              user_scope_id=uuid.UUID(MEMBER), permissions={"tools": ["probe"]}))
        session.commit()
    monkeypatch.setattr(database, "_store", in_memory)
    monkeypatch.setattr(account_seal, "check", lambda user, where: True)
    permissions.invalidate_permissions_cache()
    assert permissions.resolve_allowed_tools(MEMBER) == frozenset({"probe"})
