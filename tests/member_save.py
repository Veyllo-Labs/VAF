# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What an ordinary account's settings save would change for the whole installation, asked of
the step both web lanes run (`Config.split_connection_toggles`), for the tests that hold a key
to the administrator."""
from vaf.core.config import Config

MEMBER = "ab12cd34-0000-4000-8000-0000000000fe"


def member_save(body: dict) -> dict:
    """The shared settings an ordinary account's save of ``body`` would write."""
    return Config.split_connection_toggles({}, body, MEMBER, is_admin=False)


def admin_only(key: str) -> bool:
    """An admin's save writes ``key`` and an ordinary account's does not, whatever its value."""
    return all(Config.split_connection_toggles({}, {key: value}, None, is_admin=True) == {key: value}
               and member_save({key: value}) == {}
               for value in (True, 1, "x"))
