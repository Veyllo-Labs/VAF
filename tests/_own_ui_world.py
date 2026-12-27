# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""A whole VAF for a web interface to talk to, without a model: the one `vaf server ui try` runs.

`vaf/harness/ui_try.py` is the server, and it says what it answers. `World` starts it below a
test's own folder, hands the simulated environments of scripts/hostile_env.py on to it, ends it
by force, and signs an account in. So what holds here holds for the server a person tries a page
on, and the reverse: tests/test_own_web_ui.py and tests/test_older_web_ui.py are its long run,
tests/test_ui_try.py its command line and its walls.
"""
import json
import os
from pathlib import Path

from vaf.core.secure_store import _atomic_write_bytes
from vaf.harness.ui_try import USERS, TryServer


def _simulated() -> dict:
    return {key: value for key, value in os.environ.items()
            if key == "VAF_SIMULATED_WINDOWS_HOME" or key.startswith("VAF_HOSTILE_")}


class World(TryServer):
    """`with World(tmp_path, ui_dir) as world:`"""

    def __init__(self, base: Path, ui_dir: Path = None):
        super().__init__(ui_dir, parent=base, extra_env=_simulated())

    def chat_file(self, chat: str) -> Path:
        return next(self.home.rglob(f"{chat}.json"))

    def spoil(self, chat: str, owner: str) -> None:
        """Break a chat for the account that owns it (`owner`: its scope), from outside: its file
        says whose it is, and holds a message no history can be built from."""
        _atomic_write_bytes(self.chat_file(chat), json.dumps({
            "id": chat, "name": "broken", "metadata": {"user_scope_id": owner}, "messages": [
                {"role": "user", "content": "x", "metadata": {"images": 5}}]}).encode())

    def sign_in(self, username: str = "alice") -> str:
        """The account's token, out of the cookie a real sign-in sets."""
        import httpx
        answer = httpx.post(f"{self.base}/api/auth/login", timeout=30, json={
            "username": username, "password": USERS[username]})
        assert answer.status_code == 200, answer.text
        return answer.cookies["vaf_token"]
