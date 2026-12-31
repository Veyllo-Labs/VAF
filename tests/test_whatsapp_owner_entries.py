# SPDX-FileCopyrightText: 2026 Veyllo GmbH
# SPDX-License-Identifier: AGPL-3.0-or-later
# Additional permissions and terms under AGPL Section 7: see LICENSING.md
"""One reader for WhatsApp's registered numbers, and whose an entry is.

`whatsapp_config.whitelist` was read by hand in ten places, each as `block.get("whitelist") or []`.
A value of another shape (a config edited by hand) raised in all of them: the settings answered
500, no message was answered and no note delivered. `messaging_connections.whatsapp_owner_entries`
is the one reader now, and `entry_belongs_to` the one answer to whose an entry is.
"""
import asyncio
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from vaf.api import whatsapp_bridge as wa
from vaf.api import whatsapp_routes as routes
from vaf.core import messaging_connections as mc
from vaf.core.config import Config
from vaf.core.platform import Platform

ADM = "ab12cd34-0000-4000-8000-0000000000aa"
ALI = "ab12cd34-0000-4000-8000-000000000001"
BOB = "ab12cd34-0000-4000-8000-000000000002"
PHONE = "+4917000000021"
CALLERS = {"admin": {"role": "admin", "user_scope_id": ADM, "username": "admin"},
           "member": {"role": "user", "user_scope_id": ALI, "username": "alice"}}
SHAPES = [5, True, 1.5, "+4917000000021", {"phone_number": PHONE}]


@pytest.fixture
def state(monkeypatch, tmp_path):
    state = {"local_admin_scope_id": ADM, "local_admin_username": "admin",
             "whatsapp_config": {"enabled": True, "whitelist": []}}
    monkeypatch.setattr(Platform, "data_dir", staticmethod(lambda: tmp_path / "data"))
    monkeypatch.setattr(Config, "APP_DIR", tmp_path / "app")
    monkeypatch.setattr(Config, "CONFIG_FILE", tmp_path / "app" / "config.json")
    monkeypatch.setattr(Config, "_filelock", None)
    monkeypatch.setattr(Config, "get", classmethod(lambda cls, key, default=None: state.get(key, default)))
    monkeypatch.setattr(Config, "load", classmethod(lambda cls: dict(state)))
    monkeypatch.setattr(Config, "save", classmethod(lambda cls, cfg: state.update(cfg)))
    monkeypatch.setattr(mc, "_ENDPOINTS_FILE", tmp_path / "data" / "messaging_endpoints.json")
    monkeypatch.setattr(wa, "_processes", {})
    monkeypatch.setattr("vaf.core.tool_dispatch._account_directory_resolver", lambda: [
        {"username": "alice", "user_scope_id": ALI, "active": True}])
    monkeypatch.setattr("vaf.core.security_events.log_security_event", lambda *a, **k: None)
    monkeypatch.setattr(routes, "log_security_event", lambda *a, **k: None)
    return state


def _req(who):
    return SimpleNamespace(state=SimpleNamespace(user=dict(CALLERS[who])))


@pytest.mark.parametrize("who", sorted(CALLERS))
@pytest.mark.parametrize("shape", SHAPES, ids=[type(s).__name__ for s in SHAPES])
def test_a_whitelist_of_another_shape_reads_as_empty(state, shape, who):
    """MUTATION: `block.get(key) or []` instead of the list check in `_channel_entries` - the
    int, bool and float rows go red."""
    state["whatsapp_config"]["whitelist"] = shape
    req = _req(who)
    number = routes.WhitelistAddRequest(phone_number=PHONE)

    assert asyncio.run(routes.get_whatsapp_config(req))["whitelist"] == []
    status = asyncio.run(routes.get_whatsapp_status(req))
    assert status["owner_number"] is None and status["whitelist_count"] == 0
    assert asyncio.run(routes.get_whatsapp_dashboard(req))["owner_numbers"] == []
    assert asyncio.run(routes.remove_whitelist_entry(req, number))["whitelist_count"] == 0
    assert Config.config_for_user(dict(state), ALI, "user")["whatsapp_config"]["whitelist"] == []

    scope, name = CALLERS[who]["user_scope_id"], CALLERS[who]["username"]
    assert wa._get_allowed_phones_for_user(name, scope) == ([], [])
    assert mc.owner_endpoints("whatsapp", name, scope) == set()
    assert mc.get_whatsapp_chat_jid_from_whitelist(scope, name) is None
    assert mc.get_whatsapp_chat_jid(scope, name) is None

    # The settings are usable again after registering the number.
    assert asyncio.run(routes.add_whitelist_entry(req, number))["status"] == "added"
    assert asyncio.run(routes.get_whatsapp_status(req))["owner_number"] == PHONE


def test_broken_entries_inside_the_list_are_skipped(state):
    """MUTATION: no type check of the number in `whatsapp_owner_entries` - red."""
    state["whatsapp_config"]["whitelist"] = [
        None, 7, "x", {}, {"phone_number": True}, {"phone_number": ["1"]}, {"phone_number": " "},
        {"phone_number": 4917000000021, "user_scope_id": ALI, "vaf_username": 3}]
    assert mc.whatsapp_owner_entries() == [
        {"phone_number": "4917000000021", "user_scope_id": ALI, "vaf_username": "3"}]
    assert asyncio.run(routes.get_whatsapp_dashboard(_req("admin")))["owner_number"] is None
    assert asyncio.run(routes.get_whatsapp_status(_req("member")))["owner_number"] == PHONE


def test_a_telegram_list_of_another_shape_does_not_hide_the_other_channels(state, monkeypatch):
    """MUTATION: read the Telegram list by hand in `get_messaging_connections` - red."""
    monkeypatch.setattr(mc, "has_channel_secret", lambda channel: True)
    monkeypatch.setattr("vaf.core.whatsapp_auth.whatsapp_auth_exists", lambda name: True)
    state["telegram_config"] = {"enabled": True, "verified": True, "whitelist": 5}
    state["whatsapp_config"]["whitelist"] = [{"phone_number": PHONE, "user_scope_id": ADM, "vaf_username": "admin"}]
    assert mc.get_messaging_connections("admin", ADM)["available"] == ["whatsapp"]


# -- whose an entry is --------------------------------------------------------------------------

@pytest.mark.parametrize("entry, caller, mine", [
    ({"user_scope_id": ALI, "vaf_username": "alice"}, ("alice", ALI), True),
    ({"user_scope_id": ALI, "vaf_username": "other"}, ("alice", ALI), True),
    ({"user_scope_id": BOB, "vaf_username": "alice"}, ("alice", ALI), False),
    ({"user_scope_id": BOB, "vaf_username": "alice"}, ("alice", None), False),
    ({"vaf_username": "alice"}, ("alice", ALI), True),
    ({"user_scope_id": " ", "vaf_username": "alice"}, ("alice", ALI), True),
    ({"vaf_username": "bob"}, ("alice", ALI), False),
    ({"vaf_username": ""}, ("", ALI), False),
    ({"vaf_username": None}, (None, ALI), False),
])
def test_an_entry_belongs_to_its_scope_and_to_its_name_only_without_one(entry, caller, mine):
    """MUTATION: `or name == username` for an entry with a scope - the third and fourth row go red."""
    assert mc.entry_belongs_to(entry, *caller) is mine


# -- one reader -----------------------------------------------------------------------------------

# What may read the list itself: the shared reader, its two writers, the per-user view config.py
# has to build alone, and the code that reads Telegram's list in Telegram's own config block.
_READERS = {
    "vaf/core/channel_pairing.py": "the writers",
    "vaf/core/config.py": "config_for_user",
    "vaf/core/messaging_connections.py": "the shared reader",
    "vaf/api/telegram_bridge.py": "telegram_config",
    "vaf/api/telegram_routes.py": "telegram_config",
    "vaf/api/security_routes.py": "telegram_config",
    "vaf/core/security_misconfig.py": "telegram_config",
    "vaf/core/thinking_mode.py": "telegram_config",
}
_TELEGRAM_NAMES = {"tc", "tg_cfg", "telegram_cfg", "telegram_config"}


def _whitelist_reads(source):
    """(line, what it is read from) of every `x.get("whitelist")` and `x["whitelist"]` read."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" \
                and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "whitelist":
            yield node.lineno, ast.unparse(node.func.value)
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) \
                and isinstance(node.slice, ast.Constant) and node.slice.value == "whitelist":
            yield node.lineno, ast.unparse(node.value)


def test_nobody_reads_the_registered_numbers_by_hand():
    """MUTATION: one `wc.get("whitelist")` back in `security_routes.py` - red."""
    root = Path(__file__).resolve().parents[1]
    found = []
    for path in sorted((root / "vaf").rglob("*.py")):
        if "node_modules" in path.parts:
            continue
        name = path.relative_to(root).as_posix()
        source = path.read_text(encoding="utf-8")
        if "whitelist" not in source:
            continue
        for line, block in _whitelist_reads(source):
            kind = _READERS.get(name)
            if kind is None or (kind == "telegram_config" and block not in _TELEGRAM_NAMES) \
                    or (kind == "the shared reader" and block not in _TELEGRAM_NAMES):
                found.append(f"{name}:{line} reads {block}")
    assert found == []
