# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""What an ordinary account's settings save would change for the whole installation, asked of
the save both web lanes run (`Config.apply_settings_save`, over a config held in memory), for the
tests that hold a key to the administrator. A body the save refuses raises here as it does there:
nothing is read as "left out" that was never judged."""
from contextlib import nullcontext
from unittest import mock

from vaf.core.config import Config

MEMBER = "ab12cd34-0000-4000-8000-0000000000fe"


def member_save(body: dict) -> dict:
    """The shared settings an ordinary account's save of ``body`` would write."""
    saved = []
    with mock.patch.object(Config, "load", lambda: {}), mock.patch.object(Config, "save", saved.append), \
            mock.patch.object(Config, "_locked", lambda: nullcontext()), \
            mock.patch.object(Config, "_refuse_if_unreadable", lambda: None):
        Config.apply_settings_save(body, user_scope_id=MEMBER, is_admin=False)
    stored, = saved
    return {k: v for k, v in stored.items() if k not in ("tts_auto_speak_by_scope", "connection_enabled_by_scope")}


def admin_only(key: str) -> bool:
    """An admin's save writes ``key`` and an ordinary account's does not, whatever its value. The
    admin's half asks the one step that tells the two apart: the whole save would put an API key
    into the encrypted store."""
    return all(Config.split_connection_toggles({}, {key: value}, None, is_admin=True) == {key: value}
               and member_save({key: value}) == {}
               for value in (True, 1, "x"))
