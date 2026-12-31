# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The account-level tool allowlist: a framework primitive, enforced where every lane runs.

MEASURED BEFORE BUILDING (2026-08-01, re-measured on the live code rather than recited from
a plan): `LocalUser.permissions["tools"]` was written by the admin routes, mirrored back for
display, and read by NOTHING else in the repository. The JWT carries no permissions, so the
value could not even reach the agent process. An admin unticked the coder for a user and
that user's chat still received the full registry; the UI said so honestly since a19.

WHERE ENFORCEMENT SITS, and why exactly there: in the funnel (`ToolCaller.execute`), after
the hard policy block and BEFORE the embedder's authorizer - an account-level ban must not
be overridable by an `allow()`. One check in the funnel covers every lane the funnel
serves; five per-lane checks is the shape where four are forgotten. Inside the coder the
allowlist crosses the process boundary as data (`VAF_ALLOWED_TOOLS`, tool NAMES only),
mirroring the identity vars - the child must agree with the chat lane about what an
account may run, without re-asking the resolver mid-run.

WHERE THE LIST COMES FROM: the process-wide resolver an application registers via
`set_account_allowlist_resolver` (the framework primitive; the harness registers its
auth-DB resolver in vaf/main.py, pinned by tests/test_account_allowlist_wiring.py).
Framework contract, each choice against its failure mode: unregistered = unrestricted (a
bare library embedder has not opted in and must not be locked out by a default); None =
unrestricted; any other answer is normalized to a frozenset and an EMPTY answer allows
nothing; a RAISING registered resolver is a refusal, the authorizer's polarity - a broken
guard must not quietly become no guard.

HARNESS SEMANTICS, pinned one layer down in `vaf.auth.permissions` (each choice has a
failure mode on the other side): the stored list is an ALLOWLIST; absent row / absent key /
EMPTY stored list = unrestricted, because `[]` is the API model's creation default and
would otherwise lock out every route-created user; the reserved entry "!none" alone, and any
value that is no list of names, allow nothing; admins are never restricted; an auth DB that
cannot be asked raises, which the funnel refuses (tests/test_permissions_unreadable.py).
"""
import pytest

from vaf.core.tool_dispatch import ToolCaller, set_account_allowlist_resolver

SCOPE = "ab12cd34-0000-4000-8000-000000000001"


class _Probe:
    name = "probe"
    description = "x"
    parameters = {"type": "object", "properties": {}}
    identity_kwargs = ()

    def run(self, **kwargs):
        return "RAN"


def _caller(**kw):
    return ToolCaller({"probe": _Probe()}, **kw)


@pytest.fixture(autouse=True)
def _no_db_cache(monkeypatch):
    """Each test states its own resolver answer; nothing here may touch a real DB."""
    import vaf.auth.permissions as perms
    monkeypatch.setattr(perms, "_cache", {})
    yield


@pytest.fixture(autouse=True)
def _registry_isolated():
    """Save/RESTORE the process-global registry, never bare-clear it.

    Restoring matters: test_integrity.py imports vaf.main in-process, which registers the
    REAL harness resolver for the rest of a single-process suite run - parity with the old
    hard import, and clearing it here would make suite behavior depend on file order.
    Each test in this file starts from an empty registry and states its own answer.
    """
    from vaf.core.tool_dispatch import get_account_allowlist_resolver
    previous = get_account_allowlist_resolver()
    set_account_allowlist_resolver(None)
    yield
    set_account_allowlist_resolver(previous)


def _resolver(answer):
    if isinstance(answer, Exception):
        def _raise(scope):
            raise answer
        set_account_allowlist_resolver(_raise)
    else:
        set_account_allowlist_resolver(lambda scope: answer)


# ── the funnel refusal ──────────────────────────────────────────────────────────────

def test_a_blocked_tool_is_refused_for_a_scoped_user():
    _resolver(frozenset({"something_else"}))

    out = _caller(user_scope_id=SCOPE, user_role="user").execute("probe", {})

    assert out.startswith("Security Error:"), out
    assert "not enabled for your account" in out


def test_an_allowed_tool_runs():
    _resolver(frozenset({"probe"}))

    assert _caller(user_scope_id=SCOPE, user_role="user").execute("probe", {}) == "RAN"


def test_unrestricted_accounts_run_everything():
    _resolver(None)

    assert _caller(user_scope_id=SCOPE, user_role="user").execute("probe", {}) == "RAN"


def test_no_registered_resolver_means_unrestricted():
    """The embedded-library default: an application that registered nothing has not opted
    into account policy, and a scoped caller must not be locked out by a default."""
    assert _caller(user_scope_id=SCOPE, user_role="user").execute("probe", {}) == "RAN"


def test_an_admin_is_never_restricted():
    """Same rule as every other gate - and the reason the check consults the shared
    `policy_admin_flag` instead of growing its own idea of admin."""
    _resolver(frozenset({"something_else"}))

    assert _caller(user_scope_id=SCOPE, user_role="admin").execute("probe", {}) == "RAN"


def test_admins_and_scopeless_callers_never_consult_the_resolver():
    """Exemptions sit BEFORE the resolver, framework-side: the resolver answers "which
    list for this scope", never "who is exempt" - a resolver that crashed on the admin's
    scope must not be able to lock the admin out either."""
    called = []
    set_account_allowlist_resolver(lambda scope: called.append(scope) or frozenset())

    assert _caller().execute("probe", {}) == "RAN"
    assert _caller(user_scope_id=SCOPE, user_role="admin").execute("probe", {}) == "RAN"
    assert called == [], "the resolver was consulted for an exempt caller"


def test_a_raising_registered_resolver_fails_closed():
    """The authorizer's polarity, not the event sink's: a registered guard that crashed
    must refuse, because a crash is indistinguishable from a guard that never ran."""
    _resolver(RuntimeError("backend exploded"))

    out = _caller(user_scope_id=SCOPE, user_role="user").execute("probe", {})
    assert out.startswith("Security Error:"), out
    assert out != "RAN"
    assert "resolver failed" in out


def test_the_harness_resolver_raises_what_it_cannot_read(monkeypatch):
    """An unreachable DB is no answer, and above all not "no restriction": an account's
    sign-in, its automations and its running turns outlive the database.
    MUTATION: answer None in the `except` of `_resolve_cached` - red."""
    import vaf.auth.permissions as perms

    def _boom(scope):
        raise RuntimeError("db exploded")

    monkeypatch.setattr(perms, "_lookup_allowed_tools", _boom)
    with pytest.raises(perms.PermissionsUnreadable) as raised:
        perms.resolve_allowed_tools(SCOPE)
    assert str(raised.value.__cause__) == "db exploded"


def test_the_ban_cannot_be_overridden_by_an_authorizer_allow():
    """Order is the contract: the account ban sits BEFORE the authorizer, so an embedder's
    blanket allow() cannot lift what the admin revoked."""
    _resolver(frozenset({"something_else"}))

    caller = _caller(user_scope_id=SCOPE, user_role="user",
                     authorize=lambda req: req.allow("yes, everything"))

    out = caller.execute("probe", {})
    assert "not enabled for your account" in out


# ── the framework contract of the resolver primitive ──────────────────────────────────

def test_the_answer_is_normalized_to_a_frozenset():
    """A list answer would pass a membership check by accident; the contract says the
    framework normalizes, so the TYPE is asserted, not just the behavior. Blank names are
    dropped - a resolver that pads with empty strings has not allowed anything by it."""
    from vaf.core.tool_dispatch import resolve_account_allowlist

    set_account_allowlist_resolver(lambda scope: ["probe", " ", ""])
    assert resolve_account_allowlist(SCOPE) == frozenset({"probe"})
    assert isinstance(resolve_account_allowlist(SCOPE), frozenset)

    set_account_allowlist_resolver(lambda scope: (t for t in ("a", "b")))
    assert resolve_account_allowlist(SCOPE) == frozenset({"a", "b"})


def test_an_empty_answer_allows_nothing():
    """Framework contract: EMPTY means nothing allowed. The harness's "empty stored list =
    unrestricted" rule is a statement about ITS API-model default and lives one layer down,
    in _tools_from_permissions - it must not creep into the framework primitive."""
    _resolver(frozenset())

    out = _caller(user_scope_id=SCOPE, user_role="user").execute("probe", {})
    assert "not enabled for your account" in out


def test_detaching_the_resolver_restores_unrestricted():
    _resolver(frozenset({"something_else"}))
    set_account_allowlist_resolver(None)

    assert _caller(user_scope_id=SCOPE, user_role="user").execute("probe", {}) == "RAN"


def test_the_framework_never_imports_the_harness_auth():
    """The conversion's success measure: the funnel and the coder consult the registered
    resolver and import nothing from vaf.auth. Source-text scan on purpose - it also sees
    function-local imports, which is exactly where the two deleted ones sat."""
    import vaf.core.tool_dispatch as td
    import vaf.tools.coder as coder

    for mod in (td, coder):
        src = open(mod.__file__, "rb").read().decode("utf-8", errors="replace")
        assert "vaf.auth" not in src, (
            f"{mod.__name__} reaches into the harness auth layer again - consult "
            f"get_account_allowlist_resolver(); the harness registers in vaf/main.py"
        )


# ── the pinned resolver semantics ───────────────────────────────────────────────────

@pytest.mark.parametrize("perms_value", [None, {}, {"tools": None}, {"tools": []}, {"other": 1}])
def test_absent_or_empty_means_unrestricted(monkeypatch, perms_value):
    import vaf.auth.permissions as perms
    monkeypatch.setattr(perms, "_lookup_allowed_tools",
                        lambda scope: perms._tools_from_permissions(perms_value))

    assert perms.resolve_allowed_tools(SCOPE) is None


def test_a_real_list_becomes_the_allowlist(monkeypatch):
    import vaf.auth.permissions as perms
    monkeypatch.setattr(perms, "_lookup_allowed_tools",
                        lambda scope: perms._tools_from_permissions({"tools": ["a", "b", ""]}))

    assert perms.resolve_allowed_tools(SCOPE) == frozenset({"a", "b"})


@pytest.mark.parametrize("stored, allowed", [
    ({"tools": ["!none"]}, set()),
    ({"tools": ["!none", "a"]}, {"a"}),         # names win over the reserved entry
    ({"tools": "web_search"}, set()),
    ({"tools": {"web_search": True}}, set()),
    ({"tools": [""]}, set()),
    ({"tools": [None, 7]}, set()),
    ({"tools": 0}, set()),
    (["web_search"], set()),
    ("", set()),
])
def test_a_limit_nobody_can_read_allows_nothing(stored, allowed):
    """MUTATION: read the reserved entry as a list without names = None; read a value that is
    no list as None - red."""
    import vaf.auth.permissions as perms
    for read, key in ((perms._tools_from_permissions, "tools"),
                      (perms._workflows_from_permissions, "workflows")):
        value = {key: stored["tools"]} if isinstance(stored, dict) else stored
        assert read(value) == frozenset(allowed)


def test_a_revocation_beats_the_cache(monkeypatch):
    import vaf.auth.permissions as perms

    answers = [frozenset({"a"}), frozenset()]
    monkeypatch.setattr(perms, "_lookup_allowed_tools", lambda scope: answers.pop(0))

    assert perms.resolve_allowed_tools(SCOPE) == frozenset({"a"})
    assert perms.resolve_allowed_tools(SCOPE) == frozenset({"a"})   # cached
    perms.invalidate_permissions_cache(SCOPE)
    assert perms.resolve_allowed_tools(SCOPE) == frozenset()


# ── the coder half ──────────────────────────────────────────────────────────────────

def test_the_child_reads_the_allowlist_from_the_env(monkeypatch):
    from vaf.tools.coder import _caller_allowed_tools

    monkeypatch.setenv("VAF_ALLOWED_TOOLS", "read_file,write_file")
    assert _caller_allowed_tools(SCOPE, "user") == frozenset({"read_file", "write_file"})


def test_env_absent_and_no_scope_means_unrestricted(monkeypatch):
    from vaf.tools.coder import _caller_allowed_tools

    monkeypatch.delenv("VAF_ALLOWED_TOOLS", raising=False)
    assert _caller_allowed_tools(None, None) is None


def test_the_parent_asks_the_registered_resolver(monkeypatch):
    """Parent side, env absent: the coder consults the SAME registry as the funnel, so
    the two lanes cannot disagree about what an account may run."""
    from vaf.tools.coder import _caller_allowed_tools

    monkeypatch.delenv("VAF_ALLOWED_TOOLS", raising=False)
    _resolver(["read_file"])
    assert _caller_allowed_tools(SCOPE, "user") == frozenset({"read_file"})
    assert _caller_allowed_tools(SCOPE, "admin") is None   # shared exemption rule


def test_a_raising_resolver_propagates_out_of_the_coder_helper(monkeypatch):
    """No silent fallback to unrestricted: run() resolves once at the top, so a raising
    registered resolver fails the whole coder call closed instead of handing the child a
    full registry."""
    from vaf.tools.coder import _caller_allowed_tools

    monkeypatch.delenv("VAF_ALLOWED_TOOLS", raising=False)
    _resolver(RuntimeError("backend exploded"))
    with pytest.raises(RuntimeError):
        _caller_allowed_tools(SCOPE, "user")


def test_the_spawn_env_carries_the_allowlist():
    """Same AST assertion shape as the identity transport: the wiring as code, not prose."""
    import ast

    import vaf.tools.coder as mod

    tree = ast.parse(open(mod.__file__, "rb").read())
    run_fn = next(
        fn
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef) and node.name == "CodingAgentTool"
        for fn in node.body
        if isinstance(fn, ast.FunctionDef) and fn.name == "run"
    )
    assigned = {
        n.slice.value
        for n in ast.walk(run_fn)
        if isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant)
        and n.slice.value == "VAF_ALLOWED_TOOLS"
    }
    assert assigned, "the spawn env no longer carries the account allowlist"


def test_coder_only_names_match_what_the_coder_actually_builds():
    """The picker universe cannot drift from the child's registry.

    Every literal key the coder assigns into `self.local_tools` is either a tool that also
    exists on the main registry (governable from the normal picker list) or is declared in
    CODER_ONLY_TOOL_NAMES (governable via the tool-universe endpoint). A key in neither is
    a tool the admin cannot express an opinion about - the exact gap the owner named for
    bash.
    """
    import ast

    import vaf.tools.coder as mod
    from vaf.tools.coder import CODER_ONLY_TOOL_NAMES

    shared_with_main = {
        "write_file", "edit_file", "read_file", "list_files",
        "python_sandbox", "linter", "codesearch", "render_check", "code_audit",
        "ssh",          # the main agent's ssh tool, registered for a deploy_to run only
        "ftp",          # the main agent's ftp tool, registered for a deploy_to=ftps:// run only
    }
    tree = ast.parse(open(mod.__file__, "rb").read())
    assigned_keys = {
        node.targets[0].slice.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Subscript)
        and isinstance(node.targets[0].value, ast.Attribute)
        and node.targets[0].value.attr == "local_tools"
        and isinstance(node.targets[0].slice, ast.Constant)
        and isinstance(node.targets[0].slice.value, str)
    }
    ungoverned = assigned_keys - shared_with_main - set(CODER_ONLY_TOOL_NAMES)
    assert not ungoverned, (
        f"coder inner tools the admin cannot govern: {sorted(ungoverned)} - add them to "
        f"CODER_ONLY_TOOL_NAMES (picker) or to the shared set here (with the main tool)"
    )
    assert set(CODER_ONLY_TOOL_NAMES).isdisjoint(shared_with_main)


def test_the_universe_endpoint_offers_bash():
    import asyncio

    from vaf.api.user_routes import tool_universe

    out = asyncio.run(tool_universe(_={"role": "admin"}))
    assert "bash" in out["coder_only"]


def test_the_universe_endpoint_reports_a_failure_instead_of_an_empty_list(monkeypatch):
    """The picker takes a list as loaded; an empty one would let a preset be saved without
    the coder's tools."""
    import asyncio
    import sys
    import types

    from fastapi import HTTPException

    from vaf.api.user_routes import tool_universe

    # A coder module without the declaration: the route's import fails.
    monkeypatch.setitem(sys.modules, "vaf.tools.coder", types.ModuleType("vaf.tools.coder"))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(tool_universe(_={"role": "admin"}))
    assert exc.value.status_code == 503


def test_a_coder_tool_the_main_registry_lacks_is_never_granted_by_name_only():
    """The picker's row for a coder name the main registry lacks carries no `account_opt_in`
    flag (the route returns bare names), so Standard grants it by name. A coder-only tool that
    must be granted only by name would slip into every Standard account; such a tool needs the
    route to carry the flag first."""
    import importlib
    import inspect
    import pkgutil
    import re
    from pathlib import Path

    import vaf.tools
    from vaf.tools.base import BaseTool
    from vaf.tools.coder import CODER_ONLY_TOOL_NAMES

    agent_src = (Path(__file__).resolve().parents[1] / "vaf" / "core" / "agent.py").read_bytes().decode("utf-8")
    excluded_block = re.search(r"MAIN_AGENT_EXCLUDED_TOOLS = \[(.*?)\]", agent_src, flags=re.S)
    assert excluded_block, "Agent._load_tools no longer names the tools it keeps from the main agent"
    excluded = set(re.findall(r'"(\w+)"', excluded_block.group(1)))

    classes = {}
    for _, name, _ in pkgutil.iter_modules(vaf.tools.__path__):
        try:
            module = importlib.import_module(f"vaf.tools.{name}")
        except Exception:
            continue
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, BaseTool) and obj is not BaseTool and isinstance(getattr(obj, "name", None), str):
                classes.setdefault(obj.name, set()).add(obj)

    coder_only_rows = set()
    for name in CODER_ONLY_TOOL_NAMES:
        found = classes.get(name)
        assert found, f"no tool class declares the coder name {name!r}"
        if name in excluded or all(getattr(c, "coder_only", False) for c in found):
            coder_only_rows.add(name)
            opt_in = sorted(c.__name__ for c in found if getattr(c, "account_opt_in", False))
            assert not opt_in, (
                f"{name!r} is granted only by name ({opt_in}) but the picker's row for it has no flag, "
                f"so Standard would grant it; carry account_opt_in through GET /api/users/tool-universe first")
    # The guard must cover the rows that exist today, or it checks nothing.
    assert {"bash", "run_tests", "project_history", "project_rollback"} <= coder_only_rows


# ── a tool that is not in "everything" (BaseTool.account_opt_in) ─────────────

class _OptInProbe(_Probe):
    account_opt_in = True


def _opt_in_caller(**kw):
    return ToolCaller({"probe": _OptInProbe()}, **kw)


def test_the_host_tools_are_granted_by_name():
    """host_bash and python_exec are this computer, as the user VAF runs as: the standard
    preset and "no list" leave them out, the admin names them per account. MUTATION: drop
    account_opt_in from either - red."""
    from vaf.core.tool_contract import tool_list_entry
    from vaf.tools.host_bash import HostBashTool
    from vaf.tools.python_exec import PythonExecTool
    for cls in (HostBashTool, PythonExecTool):
        assert cls.account_opt_in is True, cls.name
        assert tool_list_entry(cls.name, cls)["account_opt_in"] is True, cls.name


@pytest.mark.parametrize("answer", [None, "unregistered"])
def test_an_opt_in_tool_is_not_part_of_everything(answer):
    """A missing or empty list means "everything" for the other tools (the admin UI's creation
    default). A tool of this weight must not reach every account the day it ships."""
    if answer != "unregistered":
        _resolver(answer)
    out = _opt_in_caller(user_scope_id=SCOPE, user_role="user").execute("probe", {})
    assert out.startswith("Security Error:") and "not enabled for your account" in out


def test_an_opt_in_tool_runs_when_the_list_names_it():
    _resolver(frozenset({"probe"}))
    assert _opt_in_caller(user_scope_id=SCOPE, user_role="user").execute("probe", {}) == "RAN"


def test_an_admin_and_the_machine_owner_always_have_it():
    _resolver(None)
    assert _opt_in_caller(user_scope_id=SCOPE, user_role="admin").execute("probe", {}) == "RAN"
    assert _opt_in_caller().execute("probe", {}) == "RAN", "a scopeless caller is the owner"


def test_the_listing_answer_hides_it_the_same_way():
    """The tool lists ask the same function; handed the tool, they hide it too."""
    from vaf.core.tool_dispatch import account_allows_tool
    _resolver(None)
    assert account_allows_tool("probe", SCOPE, "user", tool=_OptInProbe()) is False
    assert account_allows_tool("probe", SCOPE, "user", tool=_Probe()) is True
    assert account_allows_tool("probe", SCOPE, "user") is True, "without the tool: the plain rule"


def test_an_empty_stored_list_does_not_grant_it():
    """The harness resolver turns an EMPTY stored list into None (unrestricted); for an
    opt-in tool that is still no grant."""
    import vaf.auth.permissions as perms
    assert perms._tools_from_permissions({"tools": []}) is None
    _resolver(perms._tools_from_permissions({"tools": []}))
    out = _opt_in_caller(user_scope_id=SCOPE, user_role="user").execute("probe", {})
    assert out.startswith("Security Error:")
