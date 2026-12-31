# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""An account store for tests, behind VAF's REAL permission lookup (vaf/auth/permissions.py).

Not a test module: tests import it (`from account_store import install`), like server_app.
The store can be down, slow, or hold one permissions value per account scope; the lookup, its
cache, its outage memory and the two registered resolvers are the product's own.
"""
import asyncio
import contextlib
from types import SimpleNamespace


class AccountStore:
    def __init__(self):
        self.down = False
        self.delay = 0.0
        self.permissions = {}      # scope -> what the account's row holds
        self.calls = 0

    @contextlib.asynccontextmanager
    async def _session(self):
        self.calls += 1
        if self.down:
            raise ConnectionRefusedError("store down")
        if self.delay:
            await asyncio.sleep(self.delay)
        yield self

    async def execute(self, query):
        # The lookup asks for one scope: the only bound value of its WHERE clause.
        [scope] = [str(v) for v in query.compile().params.values()]
        row = None
        if scope in self.permissions:
            row = SimpleNamespace(permissions=self.permissions[scope], is_active=True, username="alice")
        return SimpleNamespace(scalar_one_or_none=lambda: row)


def install(monkeypatch) -> AccountStore:
    """A reachable, empty store with nothing cached, and the product's resolvers registered.
    Undone with `monkeypatch`."""
    import vaf.auth.database as database
    from vaf.auth import account_seal, permissions
    from vaf.core import tool_dispatch
    from vaf.core.outage import OutageMemory
    store = AccountStore()
    monkeypatch.setattr(database, "get_auth_db", store._session)
    monkeypatch.setattr(account_seal, "check", lambda user, **k: True)
    monkeypatch.setattr(permissions, "_store_url", lambda: "postgresql://test-store")
    monkeypatch.setattr(permissions, "_store_down", OutageMemory(permissions._STORE_DOWN_S))
    for cache in ("_cache", "_wf_cache", "_bypass_cache"):
        monkeypatch.setattr(permissions, cache, {})
    monkeypatch.setattr(tool_dispatch, "_account_allowlist_resolver", permissions.resolve_allowed_tools)
    monkeypatch.setattr(tool_dispatch, "_workflow_allowlist_resolver",
                        permissions.resolve_allowed_workflows)
    return store
