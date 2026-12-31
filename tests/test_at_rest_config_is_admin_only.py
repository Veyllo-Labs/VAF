# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The switches that protect the data are not personal preferences.

There is one config.json, so every key in it is the administrator's: both the
HTTP save (`config_routes.py`) and the WebSocket save take nothing shared from a
non-admin's body (`Config.split_connection_toggles`).

The at-rest round added six keys while the rule was still a list of forbidden
names, and put none of them on it, so a non-admin could have turned off the encryption of everyone's chats, opened the
tolerant read back up, removed the terminal password gate, or switched on the
log that writes the whole assembled prompt - decrypted memories included - to
disk. Each of those is an instance-wide security decision.

The test enumerates the six by name on purpose. A membership check written as
"every key added by this round" would need the round to be identifiable at
runtime, and a future seventh key would slip past a clever assertion just as
easily as it slipped past review.
"""
import pytest

from member_save import MEMBER, admin_only
from vaf.core.config import Config

AT_REST_POLICY_KEYS = (
    "file_encryption_enabled",
    "allow_plaintext_at_rest",
    "cli_password_gate",
    "prompt_log_full_enabled",
    "secure_store_kek_backend",
    "context_archive_max_age_days",
)


@pytest.mark.parametrize("key", AT_REST_POLICY_KEYS)
def test_the_key_is_admin_only(key):
    """MUTATION: let a non-admin's save keep one (in `split_connection_toggles`) and its case goes red."""
    assert admin_only(key), (
        f"{key} decides at-rest protection for the whole instance and would be "
        f"writable by any non-admin account"
    )


@pytest.mark.parametrize("key", AT_REST_POLICY_KEYS)
def test_a_non_admin_save_cannot_carry_the_key(key):
    """And the account's own choice in the same save is kept, so the step drops keys, not
    saves."""
    body = {key: False, "tts_auto_speak": True}

    existing = {}
    assert Config.split_connection_toggles(existing, body, MEMBER, is_admin=False) == {}
    assert existing == {"tts_auto_speak_by_scope": {MEMBER: True}}


def test_every_at_rest_key_really_exists():
    """A typo here would make the whole file pass while protecting nothing."""
    for key in AT_REST_POLICY_KEYS:
        assert key in Config.DEFAULTS, f"{key} is not a real config key"
