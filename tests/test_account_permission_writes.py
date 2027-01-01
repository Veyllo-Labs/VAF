# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An account's permission record can be changed through the admin route, again and again.

`permissions` is a sealed column (vaf/auth/account_seal.py). The seal's mapper hook rebuilds
the OLD values from the ORM's attribute history and refuses the write when the old seal does
not match them. The admin route used to change the loaded dict in place and assign the same
object back, so the "old" value the hook read was already the new one: every edit of an account
whose record was not empty answered 500 "changed outside VAF", and the web's hands-off switch
for one's own account could be turned on once and never off again. Only an empty record took
the write, because `or {}` built a new dict.

Everything here runs the real route behind the real app of tests/auth_harness.py, on a real
SQLAlchemy session with the seal hook installed and enforced; the only fakes are the
revocation calls and the cache clearing, which are recorded instead of acting on this machine.
tests/test_account_revocation.py pins the call ORDER of the same route over a fake session.

MUTATIONS, each turns the named test red:
- `permissions = user.permissions or {}` back in update_user (vaf/api/user_routes.py)
  -> test_own_hands_off_switch_turns_off_and_on, test_narrowing_tools_is_stored_and_stops_work,
     test_edit_dialog_body_saves_a_non_empty_record, test_every_field_subset_over_every_start_record,
     test_no_in_place_permission_write_in_vaf;
- `narrowed` left out of `stop=` -> test_narrowing_tools_is_stored_and_stops_work;
- the re-seal `target.seal = compute(...)` dropped from `_before_update`
  -> test_own_hands_off_switch_turns_off_and_on and the other route tests;
- one permission field not written -> test_every_field_subset_over_every_start_record;
- the `res.ok` branch dropped from the self switch, or its `loadUsers()` moved into one path
  -> test_self_switch_reports_a_failed_save.
"""
import ast
import itertools
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from auth_harness import Harness
from vaf.auth.models import LocalUser

ROOT = Path(__file__).resolve().parents[1]

START_RECORDS = {
    "none": None,
    "empty": {},
    "tools": {"tools": ["read_file", "host_bash"]},
    "bypass": {"confirmation_bypass": True},
    "all": {"email": "old@example.com", "tools": ["read_file", "host_bash"],
            "workflows": ["wf-a", "wf-b"], "confirmation_bypass": True},
}
SENT = {"email": "new@example.com", "tools": ["read_file"], "workflows": ["wf-b"],
        "confirmation_bypass": False}
SUBSETS = [combo for n in range(1, len(SENT) + 1) for combo in itertools.combinations(SENT, n)]


@pytest.fixture
def h(monkeypatch):
    harness = Harness(monkeypatch)
    from vaf.auth import permissions
    from vaf.core import revocation
    harness.calls = []
    monkeypatch.setattr(permissions, "invalidate_permissions_cache",
                        lambda scope=None: harness.calls.append(("invalidate", scope)))
    for name in ("revoke_account", "restore_account", "stop_account_work"):
        monkeypatch.setattr(revocation, name,
                            lambda scope, _n=name: harness.calls.append((_n, scope)))
    return harness


def _set_record(h, username, record):
    """Store `record` the way VAF would: an ORM write, re-sealed by the hook."""
    with Session(h.engine) as s:
        from sqlalchemy import func, select
        user = s.execute(select(LocalUser).where(func.lower(LocalUser.username)
                                                 == username.lower())).scalar_one()
        user.permissions = None if record is None else {k: (list(v) if isinstance(v, list) else v)
                                                        for k, v in record.items()}
        s.commit()


def _assert_sealed(h, username):
    from vaf.auth import account_seal
    assert account_seal.is_sealed(h.user(username)), f"{username}'s row lost its seal"
    assert h.kinds("account_seal_broken") == []


def test_own_hands_off_switch_turns_off_and_on(h):
    """The machine owner's own account: on, off, on, off, each stored and sealed."""
    owner_id, _ = h.add_user("owner", "owner-password-1", role="admin", no_second_factor=True)
    admin = h.client(None)
    for value in (True, False, True, False):
        r = admin.put(f"/api/users/{owner_id}", json={"confirmation_bypass": value})
        assert r.status_code == 200, r.text
        assert (h.user("owner").permissions or {}).get("confirmation_bypass") is value
        _assert_sealed(h, "owner")


def test_narrowing_tools_is_stored_and_stops_work(h):
    alice_id, _ = h.add_user("alice", "alice-password-1", no_second_factor=True)
    _set_record(h, "alice", {"tools": ["read_file", "host_bash"]})
    scope = str(h.user("alice").user_scope_id)
    r = h.client(None).put(f"/api/users/{alice_id}", json={"tools": ["read_file"]})
    assert r.status_code == 200, r.text
    assert h.user("alice").permissions["tools"] == ["read_file"]
    assert h.calls.count(("stop_account_work", scope)) == 1
    assert ("invalidate", scope) in h.calls
    _assert_sealed(h, "alice")


def test_edit_dialog_body_saves_a_non_empty_record(h):
    """The user manager's dialog sends every field at once (SettingsModal.tsx handleUpdateUser)."""
    h.add_user("owner", "owner-password-1", role="admin", no_second_factor=True)
    alice_id, _ = h.add_user("alice", "alice-password-1", no_second_factor=True)
    _set_record(h, "alice", START_RECORDS["all"])
    body = {"email": "alice@example.com", "role": "user", "is_active": False,
            "tools": ["read_file"], "workflows": ["wf-a"], "confirmation_bypass": False}
    r = h.client(None).put(f"/api/users/{alice_id}", json=body)
    assert r.status_code == 200, r.text
    row = h.user("alice")
    assert row.is_active is False
    assert row.permissions == {"email": "alice@example.com", "tools": ["read_file"],
                               "workflows": ["wf-a"], "confirmation_bypass": False}
    _assert_sealed(h, "alice")


@pytest.mark.parametrize("start", sorted(START_RECORDS))
def test_every_field_subset_over_every_start_record(h, start):
    """5 start records x 15 non-empty subsets of the four fields: the stored record is
    `{**start, **sent}` and the row stays sealed, every time."""
    alice_id, _ = h.add_user("alice", "alice-password-1", no_second_factor=True)
    admin = h.client(None)
    wrong = []
    for subset in SUBSETS:
        _set_record(h, "alice", START_RECORDS[start])
        sent = {k: SENT[k] for k in subset}
        r = admin.put(f"/api/users/{alice_id}", json=sent)
        stored = h.user("alice").permissions
        expected = {**(START_RECORDS[start] or {}), **sent}
        if r.status_code != 200 or stored != expected:
            wrong.append((subset, r.status_code, stored, expected))
        _assert_sealed(h, "alice")
    assert wrong == [], f"{len(wrong)} of {len(SUBSETS)} subsets wrong from {start!r}: {wrong[:3]}"


# ── the security log ───────────────────────────────────────────────────────

@pytest.mark.parametrize("sent, said", [
    ({"tools": ["read_file", "web_search"]}, "tools removed host_bash, added web_search"),
    ({"tools": ["read_file"]}, "tools removed host_bash"),
    ({"tools": []}, "tools no longer limited (before: host_bash, read_file)"),
    ({"tools": ["!none"]}, "tools removed host_bash, read_file"),
    ({"workflows": ["wf-c", "wf-a"], "tools": ["host_bash", "read_file"], "email": "x@example.com"},
     "workflows removed wf-b, added wf-c"),
    ({"tools": ["host_bash"], "workflows": []},
     "tools removed read_file; workflows no longer limited (before: wf-a, wf-b)"),
    ({"confirmation_bypass": False}, "running tools without asking no longer allowed"),
    ({"tools": ["read_file"], "confirmation_bypass": False},
     "tools removed host_bash; running tools without asking no longer allowed"),
])
def test_a_changed_list_is_one_security_event(h, sent, said):
    """MUTATION: no call in update_user; drop the removed or the added names; name the caller as the
    account - red."""
    from vaf.core.config import get_local_admin_username
    alice_id, _ = h.add_user("alice", "alice-password-1", no_second_factor=True)
    _set_record(h, "alice", START_RECORDS["all"])
    assert h.client(None).put(f"/api/users/{alice_id}", json=sent).status_code == 200
    assert h.kinds("account_tools_changed") == [{"username": "alice", "detail": f"by {get_local_admin_username()}: {said}"}]


@pytest.mark.parametrize("sent", [
    {"tools": ["host_bash", "read_file"], "workflows": ["wf-b", "wf-a"]},
    {"email": "x@example.com", "confirmation_bypass": True}, {"tools": None}])
def test_lists_that_stay_the_same_are_no_event(h, sent):
    """The dialog sends both lists with every save. MUTATION: log every save - red."""
    alice_id, _ = h.add_user("alice", "alice-password-1", no_second_factor=True)
    _set_record(h, "alice", START_RECORDS["all"])
    assert h.client(None).put(f"/api/users/{alice_id}", json=sent).status_code == 200
    assert h.kinds("account_tools_changed") == []


def test_a_first_limit_says_there_was_none_and_a_refused_change_says_nothing(h):
    """MUTATION: log before the lists are compared with what the change was made from - red."""
    alice_id, _ = h.add_user("alice", "alice-password-1", no_second_factor=True)
    url, admin = f"/api/users/{alice_id}", h.client(None)
    assert admin.put(url, json={"tools": ["bash"], "expected_tools": ["x"]}).status_code == 409
    assert h.kinds("account_tools_changed") == []
    assert admin.put(url, json={"tools": ["bash"], "workflows": ["!none"]}).status_code == 200
    (event,) = h.kinds("account_tools_changed")
    assert event["detail"].endswith(
        "tools limited to bash (no limit before); workflows limited to nothing (no limit before)")


def test_the_hands_off_switch_is_an_event_each_way(h):
    """MUTATION: log only one of the two - red."""
    alice_id, _ = h.add_user("alice", "alice-password-1", no_second_factor=True)
    url, admin = f"/api/users/{alice_id}", h.client(None)
    for wanted in (True, True, False, False):
        assert admin.put(url, json={"confirmation_bypass": wanted}).status_code == 200
    assert [e["detail"].split(": ", 1)[1] for e in h.kinds("account_tools_changed")] == [
        "running tools without asking allowed", "running tools without asking no longer allowed"]


def test_an_account_made_with_lists_says_which(h, monkeypatch):
    """One without a limit is no event. MUTATIONS: no call in create_user; the words for a changed
    account - red."""
    from vaf.auth import user_admin
    from vaf.core.config import get_local_admin_username

    async def made(db, **given):
        return SimpleNamespace(id=1, username=given["username"], permissions=given["permissions"],
                               role=given["role"], user_scope_id="ab12cd34-0000-4000-8000-000000000009")
    monkeypatch.setattr(user_admin, "create_local_user", made)
    admin = h.client(None)
    for name, more in (("bob", {}), ("carol", {"tools": ["read_file", "bash"], "workflows": ["!none"]})):
        assert admin.post("/api/users", json={"username": name, **more}).status_code == 201
    assert h.kinds("account_tools_changed") == [{"username": "carol", "detail":
        f"by {get_local_admin_username()}: new account, tools limited to bash, read_file; workflows limited to nothing"}]


def test_limits_of_an_administrator_are_no_event(h, monkeypatch):
    """Nothing limits an administrator, whatever the record says; the hands-off switch counts for them
    too, and the limits begin or end with the role. MUTATIONS: read the lists of an administrator like
    anybody's, in create_user or in update_user; leave the switch out as well - red."""
    from vaf.auth import user_admin

    async def made(db, **given):
        return SimpleNamespace(id=1, username=given["username"], permissions=given["permissions"],
                               role=given["role"], user_scope_id="ab12cd34-0000-4000-8000-000000000009")
    monkeypatch.setattr(user_admin, "create_local_user", made)
    h.add_user("owner", "owner-password-1", role="admin", no_second_factor=True)
    alice_id, _ = h.add_user("alice", "alice-password-1", role="admin", no_second_factor=True)
    admin, url = h.client(None), f"/api/users/{alice_id}"
    assert admin.post("/api/users", json={"username": "carol", "role": "admin", "tools": ["bash"]}).status_code == 201
    assert admin.put(url, json={"tools": ["bash"]}).status_code == 200
    assert h.kinds("account_tools_changed") == []
    for body in ({"tools": ["bash", "read_file"], "confirmation_bypass": True}, {"role": "user"}, {"role": "admin"}):
        assert admin.put(url, json=body).status_code == 200
    assert [e["detail"].split(": ", 1)[1] for e in h.kinds("account_tools_changed")] == [
        "running tools without asking allowed", "tools limited to bash, read_file (no limit before)",
        "tools no longer limited (before: bash, read_file)"]


@pytest.mark.parametrize("change, said", [
    (lambda p: {"confirmation_bypass": True}, "running tools without asking allowed"),
    (lambda p: p["tools"].remove("host_bash") or {"tools": p["tools"]}, "tools removed host_bash")])
def test_the_terminals_way_says_it_too_and_a_list_changed_in_place_as_well(h, change, said):
    """`change` may hand back the very list it was given. MUTATIONS: no call in set_allowed_lists; hand
    out the stored lists themselves, so before and after are one - red."""
    from vaf.auth.user_admin import set_allowed_lists
    h.add_user("alice", "alice-password-1", no_second_factor=True)
    _set_record(h, "alice", {**START_RECORDS["all"], "confirmation_bypass": False})
    alice_id = h.user("alice").id
    h.run_db(lambda db: set_allowed_lists(db, alice_id, change))
    _assert_sealed(h, "alice")
    assert [e["detail"] for e in h.kinds("account_tools_changed")] == [f"by a terminal on this machine: {said}"]


# ── the class, statically ───────────────────────────────────────────────────

_MUTATORS = {"update", "setdefault", "pop", "popitem", "clear", "__setitem__", "__delitem__",
             "append", "extend", "insert", "remove", "sort", "reverse"}


def _is_permissions(node) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "permissions"


def _loaded(node) -> bool:
    """Whether the expression can be the loaded record itself: `x.permissions`, `... or {}`,
    `x.permissions if ... else ...`, or a name given to one of them on the way (`:=`)."""
    if isinstance(node, ast.BoolOp):
        return any(_loaded(v) for v in node.values)
    if isinstance(node, ast.IfExp):
        return _loaded(node.body) or _loaded(node.orelse)
    if isinstance(node, ast.NamedExpr):
        return _loaded(node.value)
    return _is_permissions(node)


def _inside(node) -> bool:
    """Whether the expression is the record or a part of it: `x.permissions[...]`, `.get(...)`."""
    if isinstance(node, ast.Subscript):
        return _inside(node.value)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        return _inside(node.func.value)
    if isinstance(node, ast.BoolOp):
        return any(_inside(v) for v in node.values)
    return _loaded(node)


def _in_place_writes(tree):
    """An alias of the loaded record (`_loaded`, also as `:=`), `<obj>.permissions[k] = ...` /
    `del`, also deeper, and `<obj>.permissions.update(...)` and its siblings, also on a list in the
    record (`<obj>.permissions["tools"].append(...)`): each leaves the loaded object to be changed
    in place."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if _loaded(node.value) and any(not _is_permissions(t) for t in targets):
                yield node.lineno, "alias"
        if isinstance(node, ast.NamedExpr) and _loaded(node.value):
            yield node.lineno, "alias"
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)):
            targets = (node.targets if isinstance(node, (ast.Assign, ast.Delete))
                       else [node.target])
            if any(isinstance(t, ast.Subscript) and _inside(t.value) for t in targets):
                yield node.lineno, "item write"
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in _MUTATORS and _inside(node.func.value)):
            yield node.lineno, f".{node.func.attr}()"


def test_the_scan_sees_each_shape():
    """MUTATION: drop one branch of `_loaded` or `_inside` - its line goes missing, red."""
    shapes = ["p = user.permissions or {}", "q = user.permissions", "user.permissions['a'] = 1",
              "del user.permissions['a']", "user.permissions.update(a=1)",
              "r = user.permissions if user else {}", "s = {} if user is None else user.permissions",
              "f(t := user.permissions)", "user.permissions['tools'].append('x')",
              "user.permissions.get('tools', []).remove('x')", "user.permissions['a']['b'] = 1",
              "(user.permissions.get('tools') or []).sort()"]
    fine = ["ok = dict(user.permissions or {})", "user.permissions = ok",
            "tools = list(user.permissions.get('tools') or [])", "n = user.permissions.get('a')",
            "has = 'x' in user.permissions['tools']"]
    found = {line for line, _ in _in_place_writes(ast.parse("\n".join(shapes + fine)))}
    assert found == set(range(1, len(shapes) + 1))


def test_no_in_place_permission_write_in_vaf():
    """A sealed column takes a NEW value: copy with `dict(x.permissions or {})`."""
    found = []
    for path in sorted((ROOT / "vaf").rglob("*.py")):
        raw = path.read_bytes()
        if b".permissions" not in raw:
            continue
        tree = ast.parse(raw, filename=str(path))
        for line, shape in _in_place_writes(tree):
            found.append(f"{path.relative_to(ROOT).as_posix()}:{line} ({shape})")
    assert found == [], "the loaded permission record is changed in place: " + ", ".join(found)


# ── the web's own switch ────────────────────────────────────────────────────

def _self_switch_block() -> str:
    src = (ROOT / "web" / "components" / "SettingsModal.tsx").read_bytes().decode("utf-8")
    src = src.replace("\r\n", "\n")
    start = src.index("label={tAdvanced('confirmationBypassSelf')}")
    end = src.index("/>", src.index("loadUsers();", start))
    return src[start:end]


def test_self_switch_reports_a_failed_save():
    """The switch ignored the answer, so a refused save looked like a switch that does not
    move. It now says so, and reloads in both cases so it shows what is stored."""
    block = _self_switch_block()
    assert re.search(r"if \(!res\.ok\)", block), block
    failed = block[block.index("if (!res.ok)"):block.index("catch (error)")]
    assert "alert(" in failed and "tAdvanced('confirmationBypassSaveFailed')" in failed, failed
    assert re.search(r"catch \(error\)\s*\{[^}]*confirmationBypassSaveFailed", block), block
    # After the try/catch closes, so it runs on success, on a refusal and on a network error.
    open_at = block.index("{", block.index("catch (error)"))
    depth, close_at = 0, None
    for i in range(open_at, len(block)):
        depth += {"{": 1, "}": -1}.get(block[i], 0)
        if depth == 0:
            close_at = i
            break
    assert close_at is not None, block
    assert "loadUsers();" not in block[:close_at], "loadUsers() runs on one path only"
    assert block[close_at + 1:].lstrip().startswith("loadUsers();"), block[close_at:]
