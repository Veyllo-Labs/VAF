# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""The page asks for the stored configuration each time Settings opens (web/app/page.tsx).

Settings saves the whole configuration it holds, so a page loaded before a provider switch in a
terminal or another window wrote the old provider back with its next save. The page has no test
runner; its source is read, comments taken out.
"""
import re
from pathlib import Path

from _web_source import strip_js_comments

_PAGE = Path(__file__).resolve().parents[1] / "web" / "app" / "page.tsx"


def test_settings_opens_on_the_stored_configuration():
    """An effect that depends on nothing but the open state sends `get_config` on the open
    socket. MUTATION: remove the effect; run it once at mount; send without the open check, which
    throws while the page still connects - red."""
    src = strip_js_comments(_PAGE.read_text(encoding="utf-8"))
    effects = [m.group(1) for m in re.finditer(
        r"useEffect\(\(\) => \{((?:(?!useEffect\().)*?)\}, \[isSettingsOpen\]\);", src, re.S)]
    asking = [body for body in effects if "get_config" in body]
    assert len(asking) == 1, effects
    guard, send = asking[0].split(".send(", 1)
    assert "isSettingsOpen" in guard and "readyState === WebSocket.OPEN" in guard
    assert "type: 'get_config'" in send


def test_the_same_configuration_again_keeps_the_draft():
    """A new object resets the draft of an open Settings (SettingsModal's effect on `config`).
    MUTATION: `setConfig(data.config)` for every answer - red."""
    src = strip_js_comments(_PAGE.read_text(encoding="utf-8"))
    handler = src.split("data.type === 'config_update'", 1)[1].split("else if", 1)[0]
    assert re.sub(r"\s+", "", handler).endswith(
        "setConfig((prev:any)=>(JSON.stringify(prev)===JSON.stringify(data.config)"
        "?prev:data.config));}")
