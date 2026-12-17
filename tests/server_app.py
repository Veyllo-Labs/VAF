# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""One server instance per test process, for the tests that only send requests through it.

Not a test module: tests import it (`from server_app import shared_app`), like auth_harness.
`vaf.harness.web_server.create_app()` returns a new instance on every call, and under the
fastapi of requirements.lock (0.136.3) a build copies every route of the router table, about
0.18 s measured (0.8 ms on 0.138, which keeps a reference instead); the request tests would
build about 180 of them in one run. A test about an instance itself (the factory, its
middleware stack, its lifespan) builds its own with `create_app()`.

Without `with TestClient(...)`: that would run the instance's lifespan, whose background
loops outlive the test (tests/conftest.py, `_no_product_loop_outlives_its_test`).

The instance is built once, by whichever test asks first and under that test's patches; a
first caller that had switched a row off (`memory_enabled`) or broken an import would freeze
a smaller instance for every later test. The build therefore refuses an instance that does
not carry every row of the router table.
"""
import functools


def _build():
    from vaf.harness.web_server import ROUTER_TABLE, create_app
    app = create_app()
    assert app.state.mounted_rows == len(ROUTER_TABLE), (
        f"the shared server instance mounted {app.state.mounted_rows} of {len(ROUTER_TABLE)} "
        "route groups; the first test to ask for it must not switch a row off")
    return app


@functools.lru_cache(maxsize=None)
def shared_app():
    return _build()
