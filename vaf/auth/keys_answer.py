# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What a request hears while the key store cannot be read: 503 with `code: keys_unavailable`, a
`Retry-After`, and nothing in the account changed.

The engine says it with one exception (`crypto.KeyStoreUnavailable`). A router whose routes ask for
a second factor is made with `route_class=KeysRoute`, so no route of it has to catch that itself;
the sign-in check in front of the routes (vaf/auth/middleware.py) answers the same.
"""
import logging

from fastapi.routing import APIRoute
from starlette.responses import JSONResponse

from vaf.auth.crypto import KeyStoreUnavailable

logger = logging.getLogger(__name__)

CODE = "keys_unavailable"
TEXT = "VAF cannot read its keys right now. Nothing was changed. Try again in a moment."
RETRY_AFTER_SECONDS = 5


def keys_unavailable(error: Exception) -> JSONResponse:
    logger.warning("A request was put off because the key store could not be read: %s", error)
    return JSONResponse(status_code=503, content={"detail": TEXT, "code": CODE},
                        headers={"Retry-After": str(RETRY_AFTER_SECONDS), "Cache-Control": "no-store"})


class KeysRoute(APIRoute):
    """Answers `KeyStoreUnavailable` with `keys_unavailable`; everything else as on any route."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def _answered(request):
            try:
                return await handler(request)
            except KeyStoreUnavailable as e:
                return keys_unavailable(e)
        return _answered
