# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""Where VAF's accounts live, and whose sign-in page is lent, are one place each, and the running
product never moves them.

`vaf.auth.database.use_auth_store` replaces the account store of a process, and
`vaf.harness.ui_bundle.lend_sign_in_from` the page a folder without one gets. Whoever calls them
decides who may sign in and where the password is typed, so their callers are listed here. Every
reader of the store goes through `get_auth_db`, which looks it up at the call.
"""
import ast
import contextlib
from pathlib import Path

import pytest

VAF = Path(__file__).resolve().parents[1] / "vaf"
#: The one module of the product that may name them: the test server of interface builders, a
#: process of its own with a throwaway home.
MAY_CALL = {"vaf/harness/ui_try.py"}


def _names(node):
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.alias):
        return node.name
    # getattr(database, "use_auth_store")
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


@pytest.mark.parametrize("seam, home, hidden", [
    ("use_auth_store", "vaf/auth/database.py", ("database._store", "auth_db._store")),
    ("lend_sign_in_from", "vaf/harness/ui_bundle.py", ("ui_bundle._stand_in",)),
])
def test_only_the_test_server_uses_the_seams_of_the_sign_in(seam, home, hidden):
    """MUTATION: call one of the two, or assign what it sets, in any other module of vaf/ - red."""
    found = set()
    for path in sorted(VAF.rglob("*.py")):
        rel = path.relative_to(VAF.parent).as_posix()
        if rel == home:
            continue
        source = path.read_text(encoding="utf-8")
        if seam in source and any(_names(node) == seam for node in ast.walk(ast.parse(source))):
            found.add(rel)
        assert not [name for name in hidden if name in source], rel
    assert found == MAY_CALL


def test_every_module_that_imported_the_door_gets_the_new_store(monkeypatch):
    """The name three route modules bound at their import reads the store at the call.
    MUTATIONS: `get_auth_db = _store` instead of the function; take no arguments - red."""
    from vaf.api import auth_routes, user_persona_routes, user_routes
    from vaf.auth import database

    given = []

    @contextlib.asynccontextmanager
    async def _store(*args, **kwargs):
        given.append((args, kwargs))
        yield "mine"

    monkeypatch.setattr(database, "_store", database._store)     # put back at the end
    database.use_auth_store(_store)

    async def _read(module):
        async with module.get_auth_db("scope", kind="x") as db:
            return db

    import asyncio
    for module in (auth_routes, user_routes, user_persona_routes, database):
        assert asyncio.run(_read(module)) == "mine", module.__name__
    assert given == [(("scope",), {"kind": "x"})] * 4


def test_the_store_is_the_shared_database_until_somebody_replaces_it():
    """MUTATION: start with another store - red."""
    from vaf.auth import database
    from vaf.memory.database import get_db
    assert database._store is get_db
